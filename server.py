"""
PLM 缺陷看板后端服务
提供静态文件服务 + /api/refresh SSE 实时刷新接口
+ 刷新页面时自动执行 Skill C(导出报表) + Skill K(重新生成看板)
"""
import os, sys, json, time, io, re, sqlite3, traceback, subprocess, threading
from datetime import datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
import pandas as pd
import requests
from collections import defaultdict

# ── 配置 ──────────────────────────────────────────
PLM_BASE = 'https://plm.xgd.com'
PERSONNEL_REPORT_ID = '1221266680132403200'
DEFECT_REPORT_ID = '1089684809031438336'
SESSION_DB = os.path.expanduser('~/.nexgo-plm/nexgo-plm.db')
WEB_ROOT = os.path.dirname(os.path.abspath(__file__))

_COLOR_PALETTE = [
    '#D9E1F2', '#FCE4D6', '#E8DAEF', '#FFF2CC', '#EAD1DC', '#CFE2F3',
    '#D5E8D4', '#FFE6CC', '#E2EFDA', '#F4CCCC', '#FDE9D9', '#EEEEEE',
    '#FFF7E6', '#D4EFDF', '#D5F5E3', '#D6EAF8', '#F9E79F', '#D2B4DE',
    '#A9DFBF', '#FADBD8', '#D4E6F1', '#F5CBA7', '#AED6F1', '#F9E6B2',
    '#D7BDE2', '#A3E4D7', '#F5B7B1', '#85C1E9', '#F8C471', '#C39BD3',
    '#F0B27A', '#82E0AA', '#F1948A', '#85C1E9', '#BB8FCE', '#73C6B6',
    '#F7DC6F', '#D7BDE2', '#A9CCE3', '#EDBB99', '#A3E4D7', '#F5B041',
    '#7FB3D8', '#D2B4DE', '#F1948A', '#A9DFBF', '#F8C471', '#85C1E9',
    '#E8DAEF', '#76D7C4', '#F5CBA7', '#C39BD3', '#82E0AA', '#F9E79F',
    '#AED6F1', '#D7BDE2', '#F0B27A', '#A3E4D7', '#F1948A', '#85C1E9',
    '#F5B041', '#7FB3D8', '#D2B4DE', '#F8C471', '#A9DFBF', '#E8DAEF',
    '#76D7C4', '#F5CBA7', '#C39BD3', '#82E0AA', '#F9E79F', '#AED6F1',
    '#D7BDE2', '#F0B27A', '#A3E4D7', '#F1948A', '#85C1E9', '#F5B041',
    '#7FB3D8', '#D2B4DE', '#F8C471', '#A9DFBF', '#E8DAEF', '#76D7C4',
    '#F5CBA7', '#C39BD3', '#82E0AA', '#F9E79F', '#AED6F1', '#D7BDE2',
    '#F0B27A', '#A3E4D7', '#F1948A', '#85C1E9', '#F5B041', '#7FB3D8',
]

def log(msg):
    ts = datetime.now().strftime('%H:%M:%S')
    line = f'[{ts}] {msg}'
    # pythonw 下 stdout 重定向时按 GBK 编码，emoji（❌ 等）会抛 UnicodeEncodeError，
    # 一旦异常冒泡可能中断刷新流程，这里必须吞掉
    try:
        print(line, flush=True)
    except Exception:
        pass
    # pythonw 无窗口运行时 stdout 不可见，同时写文件日志便于排查
    try:
        with open(os.path.join(WEB_ROOT, 'server.log'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass

def get_token():
    try:
        conn = sqlite3.connect(SESSION_DB)
        cur = conn.cursor()
        cur.execute('SELECT access_token FROM auth_session WHERE id=1')
        row = cur.fetchone()
        conn.close()
        return row[0] if row else None
    except Exception as e:
        log(f'读取Token失败: {e}')
        return None

def plm_post(report_id, token, page_no=1, page_size=10000):
    return requests.post(f'{PLM_BASE}/jmreport/show', json={
        'id': report_id, 'apiUrl': '',
        'params': json.dumps({'pageNo': page_no, 'pageSize': page_size})
    }, headers={
        'Content-Type': 'application/json;charset=UTF-8',
        'X-Access-Token': token, 'token': token
    }, timeout=120)

def fetch_personnel(token):
    """从PLM获取人员分组数据"""
    resp = plm_post(PERSONNEL_REPORT_ID, token)
    resp.raise_for_status()
    data = resp.json()
    user_list = data['result']['dataList']['PLMUserAndDeptDetail']['list']
    p2g = {}
    for u in user_list:
        name = str(u.get('username', '')).strip()
        dept = str(u.get('userdept', '')).strip()
        forbid = str(u.get('isforbid', ''))
        if name and name != 'nan' and dept and dept != 'nan' and forbid == '正常使用':
            p2g[name] = dept
    log(f'人员分组: {len(p2g)}人')
    return p2g

def build_groups(p2g):
    """构建GROUPS结构（同上位函数）"""
    group_members = defaultdict(list)
    for person, group in p2g.items():
        if person not in group_members[group]:
            group_members[group].append(person)
    android_prefixes = ['安卓', 'Android']
    android_list, other_list = [], []
    for gname, members in sorted(group_members.items(), key=lambda x: -len(x[1])):
        if any(gname.startswith(p) for p in android_prefixes):
            android_list.append((gname, members))
        else:
            other_list.append((gname, members))
    groups = android_list + other_list
    colors = {}
    for i, (gname, _) in enumerate(groups):
        colors[gname] = _COLOR_PALETTE[i % len(_COLOR_PALETTE)]
    return groups, [g for g, _ in android_list], colors

def fetch_defect_data(token):
    """从PLM获取全部产品缺陷报表数据。

    注意：服务端对深分页（OFFSET>=9000 左右）必现
    "An I/O error occurred while sending to the backend"。
    因此优先单页大 limit 取全量，绕开深分页；仅当总数超过
    单页上限时才退化为小步分页（每页 5000，OFFSET 较浅时可用）。
    """
    all_items = []
    # 第一页：直接请求足够大的 pageSize（>= 总数），一次取完
    first_size = 20000
    resp = plm_post(DEFECT_REPORT_ID, token, page_no=1, page_size=first_size)
    resp.raise_for_status()
    data = resp.json()
    table = data['result']['dataList']['BUG']
    items = table.get('list', [])
    total = table.get('count', 0)
    log(f'缺陷报表总数: {total}条')
    all_items.extend(items)
    log(f'  第1页(size={first_size}): {len(items)}条')

    # 兜底：总数超过单页上限，用 5000/页继续取（浅 OFFSET 可用）
    if total > len(all_items):
        page_size = 5000
        page = 2
        while len(all_items) < total:
            try:
                resp = plm_post(DEFECT_REPORT_ID, token, page_no=page, page_size=page_size)
                d = resp.json()
                dl = (d.get('result') or {}).get('dataList') or {}
                bug = dl.get('BUG') or {}
                items = bug.get('list', [])
            except Exception as e:
                log(f'  第{page}页取数异常: {e}')
                items = []
            if not items:
                log(f'  第{page}页返回空，停止分页（OFFSET 可能触发服务端故障）')
                break
            all_items.extend(items)
            log(f'  第{page}页: {len(items)}条 (累计 {len(all_items)}/{total})')
            page += 1
    log(f'缺陷数据获取完成: {len(all_items)}条')
    return all_items

# PLM字段 → 看板DataFrame列名 映射
COLUMN_MAP = {
    'issuenumber': '问题编号',
    'issuename': '问题名称',
    'lifecyclestate': '问题状态',
    'severityvalue': '严重程度',
    'developowner': '流程未执行人',
    'modelvalue': '机型',
    'pjname': '所属项目',
    'testfrequencyvalue': '测试轮数',
    'solphasevalue': '计划解决阶段',
    'createtime': '创建时间',
}

def items_to_df(items):
    """将PLM API返回的缺陷数据转换为DataFrame（列名与Excel一致）

    责任人口径：优先取 combinename（PLM 当前责任人），为空时回退 developowner。
    开发负责人列保留 developowner 原值。
    """
    rows = []
    for item in items:
        dev = str(item.get('developowner', '') or '').strip()
        comb = str(item.get('combinename', '') or '').strip()
        row = {}
        for api_col, df_col in COLUMN_MAP.items():
            row[df_col] = item.get(api_col, '')
        row['流程未执行人'] = comb or dev
        row['开发负责人'] = dev
        rows.append(row)
    return pd.DataFrame(rows)

# ── KPI 计算函数（与 generate_dashboard.py 保持一致） ──

def calc_overview(df):
    total_df = df[~df['问题状态'].isin(['测试审核不通过关闭', '已取消'])]
    total = len(total_df)
    closed_review = len(total_df[total_df['问题状态'].isin(['已关闭', '评审关闭', '已解决'])])
    to_verify = len(total_df[total_df['问题状态'] == '已修复待验证'])
    unrepaired = total - closed_review - to_verify
    fix_rate = round((closed_review + to_verify) / total * 100, 1) if total > 0 else 0
    close_rate = round(closed_review / total * 100, 1) if total > 0 else 0
    return {'total': int(total), 'unrepaired': int(unrepaired),
            'closed_review': int(closed_review), 'to_verify': int(to_verify),
            'fix_rate': fix_rate, 'close_rate': close_rate}

def normalize_round(val):
    if pd.isna(val) or str(val).strip() in ('', '-', '/', '无', 'V', ' '):
        return None
    s = str(val).strip()
    m = re.search(r'(?:HV|SV|RV|DVT)?[ -]*(V?\d+\.\d+)', s, re.IGNORECASE)
    if m:
        v = m.group(1)
        return v if v.startswith('V') else 'V' + v
    m = re.search(r'V?(\d+\.\d+)', s)
    if m:
        return 'V' + m.group(1)
    m = re.search(r'^TR(\d+)$', s, re.IGNORECASE)
    if m:
        return 'TR' + m.group(1)
    for kw in ['PVT', 'EVT', 'DVT', 'LMT']:
        if kw in s.upper():
            return kw
    return None

def get_group_for_person(person_str, p2g):
    if pd.isna(person_str):
        return '未分配'
    for p in str(person_str).split(','):
        p = p.strip()
        if p in p2g:
            return p2g[p]
    return '未分配'

def build_details_list(df, p2g):
    items = []
    for _, row in df.iterrows():
        raw_project = row.get('所属项目', '')
        if pd.isna(raw_project):
            project = '未指定'
        else:
            project = str(raw_project).strip() or '未指定'
        items.append({
            'id': str(row.get('问题编号', '')),
            'name': str(row.get('问题名称', ''))[:80],
            'person': str(row.get('流程未执行人', '')),
            'model': str(row.get('机型', '')),
            'project': project,
            'status': str(row.get('问题状态', '')),
            'severity': str(row.get('严重程度', '')),
            'group': get_group_for_person(row.get('流程未执行人', ''), p2g),
            'round': normalize_round(row.get('测试轮数')),
            'rawRound': str(row.get('测试轮数', '')).strip(),
            'resolvePhase': str(row.get('计划解决阶段', '')),
        })
    return items

def calc_group_stats(df, groups, android_groups):
    result = []
    for gname, members in groups:
        mask = df['流程未执行人'].apply(
            lambda x: any(m in str(x).split(',') for m in members))
        result.append({'group': gname, 'count': int(mask.sum())})
    android = sorted([r for r in result if r['group'] in android_groups],
                     key=lambda x: android_groups.index(x['group']))
    others = sorted([r for r in result if r['group'] not in android_groups],
                    key=lambda x: -x['count'])
    return android + others

def get_models(df):
    return sorted(df['机型'].dropna().unique().tolist())

PHASE_MAP = {
    'V0.1': 'EVT', 'V1.0': 'EVT', 'TR1': 'EVT', 'TR2': 'EVT',
    'V0.2': 'DVT', 'V0.3': 'DVT', 'V0.4': 'DVT', 'TR3': 'DVT', 'DVT': 'DVT',
    'V0.5': 'PVT', 'V0.6': 'PVT', 'TR4': 'PVT', 'PVT': 'PVT',
}
PHASE_ORDER = ['EVT', 'DVT', 'PVT', 'LMT']
PHASE_LABELS = {'EVT': 'EVT阶段', 'DVT': 'DVT阶段', 'PVT': 'PVT阶段', 'LMT': 'LMT阶段'}

def calc_phase_stats(items):
    counts = {}
    for d in items:
        n = d.get('round')
        if not n:
            continue
        phase = PHASE_MAP.get(n, 'LMT')
        if phase not in counts:
            counts[phase] = {'total': 0, '严重': 0, '一般': 0, '优化建议': 0}
        counts[phase]['total'] += 1
        sev = d.get('severity', '')
        if '致命' in sev or '严重' in sev:
            counts[phase]['严重'] += 1
        elif '建议' in sev:
            counts[phase]['优化建议'] += 1
        else:
            counts[phase]['一般'] += 1
    return [{'phase': p, 'label': PHASE_LABELS[p],
             'total': counts.get(p, {}).get('total', 0),
             'severe': counts.get(p, {}).get('严重', 0),
             'normal': counts.get(p, {}).get('一般', 0),
             'suggestion': counts.get(p, {}).get('优化建议', 0)}
            for p in PHASE_ORDER]

TR_PHASES = ['TR1', 'TR2', 'TR3', 'TR4', '结项']
TR_TARGETS = {'TR2': 80, 'TR3': 90, 'TR4': 93, '结项': 95}
TR_DISPLAY = ['TR1', 'TR2', 'TR3', 'TR4', '结项']

def calc_tr_closure(items):
    tr1_total = sum(1 for d in items if d.get('round') == 'TR1')
    # 总览口径（TR3/TR4/结项共用）
    total_all = len(items)
    closed_all = len([d for d in items if d.get('status') in ('已关闭', '评审关闭', '已解决')])
    rate_all = round(closed_all / total_all * 100, 1) if total_all > 0 else 0
    results = []
    for tr_name in TR_DISPLAY:
        if tr_name == 'TR1':
            results.append({'node': 'TR1', 'total': int(tr1_total), 'closed': 0, 'rate': 0, 'target': 0, 'phases': 'TR1(测试轮次)'})
            continue
        if tr_name == 'TR2':
            subset = [d for d in items if d.get('resolvePhase') in ('TR1', 'TR2')]
            total = len(subset)
            closed = len([d for d in subset if d.get('status') in ('已关闭', '评审关闭')])
            rate = round(closed / total * 100, 1) if total > 0 else 0
            phases = 'TR1+TR2(计划解决阶段)'
        else:
            total, closed, rate, phases = total_all, closed_all, rate_all, '结项'
        results.append({
            'node': tr_name, 'total': int(total), 'closed': int(closed),
            'rate': rate, 'target': TR_TARGETS.get(tr_name, 0),
            'phases': phases,
        })
    return results

def build_dashboard_data(df, p2g):
    """从DataFrame构建完整的看板JSON数据"""
    groups, android_groups, colors = build_groups(p2g)
    overview = calc_overview(df)
    all_details = build_details_list(df, p2g)
    group_stats = calc_group_stats(df, groups, android_groups)
    models = get_models(df)
    phases = calc_phase_stats(all_details)
    tr_data = calc_tr_closure(all_details)
    # 所属项目列表（按出现频次降序，未指定排最后）
    from collections import Counter
    proj_counter = Counter()
    proj_models = {}
    for d in all_details:
        p = d.get('project') or '未指定'
        m = d.get('model') or ''
        proj_counter[p] += 1
        if p not in proj_models:
            proj_models[p] = []
        if m and m not in proj_models[p]:
            proj_models[p].append(m)
    projects = [p for p, _ in proj_counter.most_common() if p != '未指定']
    if '未指定' in proj_counter:
        projects.append('未指定')
    return {
        'MODELS': models,
        'PROJECTS': projects,
        'PROJECT_MODELS': proj_models,
        'OVERVIEW': overview,
        'GROUP_STATS': group_stats,
        'ALL_DETAILS': all_details,
        'TREND': [],
        'PHASES': phases,
        'TR_DATA': tr_data,
        'GROUP_NAMES': ['全部组别'] + [g['group'] for g in group_stats],
        'GROUP_COLORS': colors,
        'GROUPS': [{'name': g[0], 'members': g[1]} for g in groups],
    }


# ── 自动刷新（Skill C 导出 + Skill K 生成） ──
AUTO_PYTHON = r'C:/Users/niyujia/.workbuddy/binaries/python/envs/default/Scripts/python.exe'
EXPORT_SCRIPT = r'C:/Users/niyujia/.workbuddy/skills/Skill C 自动导出缺陷列表/scripts/export_plm.py'
GEN_SCRIPT = r'C:/Users/niyujia/.workbuddy/skills/un10-three-tab-dashboard/scripts/generate_dashboard.py'
TR3_SCRIPT = r'C:/Users/niyujia/.workbuddy/skills/un10-three-tab-dashboard/scripts/export_tr3.py'
DEFECT_DIR = r'F:/UN10/PVT/缺陷'
AUTO_COOLDOWN_SEC = 600  # 两次自动刷新最小间隔

_refresh_lock = threading.Lock()
_refresh_state = {
    'running': False, 'last_start': None, 'last_finish': None,
    'result': '', 'stage': '', 'last_api_finish': None,
}


def _latest_report_info():
    """返回 (最新报表日期YYYYMMDD, 其文件mtime)；无报表返回 (None, 0)"""
    best_date, best_mtime = None, 0
    try:
        for f in os.listdir(DEFECT_DIR):
            if '产品问题报表' not in f or not f.endswith('.xlsx') or f.startswith('~'):
                continue
            m = re.search(r'(\d{8})', f)
            if not m:
                continue
            d = m.group(1)
            fp = os.path.join(DEFECT_DIR, f)
            mt = os.path.getmtime(fp)
            if best_date is None or (d, mt) > (best_date, best_mtime):
                best_date, best_mtime = d, mt
    except Exception as e:
        log(f'[AUTO] 扫描报表目录失败: {e}')
    return best_date, best_mtime


def _report_shape(path):
    """(行数, 列数)；失败返回 (0,0)。

    不用 ws.max_row：部分页面导出的 xlsx 没有 dimension，read_only 下读不到行，
    此时回退 pandas 取 shape。
    """
    rows = cols = 0
    try:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True)
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = next(it, None)
        cols = len(header or [])
        rows = sum(1 for _ in it)
        wb.close()
    except Exception:
        pass
    if rows == 0 or cols <= 1:
        try:
            import pandas as pd
            df = pd.read_excel(path, sheet_name=0)
            return len(df), len(df.columns)
        except Exception:
            pass
    return rows, cols


def _api_report_total():
    """PLM 当前缺陷总数（用于判断报表是否被截断）"""
    try:
        tk = get_token()
        if not tk:
            return None
        r = plm_post(DEFECT_REPORT_ID, tk, page_no=1, page_size=1)
        return r.json()['result']['dataList']['BUG'].get('count') or None
    except Exception:
        return None


def _validate_latest_report():
    """检查目录中最新的产品问题报表是否「齐全且有效」。

    齐全 = PK 头 + 体积合理 + 列数 >= 20 + 行数接近 PLM 总数。
    伪 xlsx / 11 列旧 API 版 / 被 10000 行截断的页面导出都会被跳过。
    """
    d = r'F:\UN10\PVT\缺陷'
    files = [f for f in os.listdir(d) if '产品问题报表' in f and f.endswith('.xlsx')]
    files.sort(key=lambda f: os.path.getmtime(os.path.join(d, f)), reverse=True)
    err_dir = os.path.join(d, '_error_exports')
    total = _api_report_total()
    for f in files:
        p = os.path.join(d, f)
        try:
            with open(p, 'rb') as fh:
                magic = fh.read(2)
            size = os.path.getsize(p)
        except Exception:
            continue
        if magic == b'PK' and size > 100_000:
            rows, cols = _report_shape(p)
            if cols < 20:
                log(f'[AUTO] 跳过列不全报表({cols}列): {f}')
                continue
            if total and rows < total * 0.99:
                log(f'[AUTO] 跳过行不全报表({rows}/{total}): {f}')
                continue
            return p
        # 伪报表（错误 JSON 或过小）→ 归档隔离，避免污染生成器
        try:
            os.makedirs(err_dir, exist_ok=True)
            dst = os.path.join(err_dir, f.replace('.xlsx', '_隔离伪报表.xlsx'))
            os.replace(p, dst)
            log(f'[AUTO] 隔离伪报表文件: {f} -> _error_exports')
        except Exception as e:
            log(f'[AUTO] 隔离伪报表失败 {f}: {e}')
    return None


def _run_auto_refresh(reason):
    """后台线程依次执行 Skill C → Skill K（防并发）"""
    with _refresh_lock:
        if _refresh_state['running']:
            log(f'[AUTO] 已在运行，跳过 ({reason})')
            return
        _refresh_state['running'] = True
        _refresh_state['last_start'] = datetime.now().isoformat()
        _refresh_state['result'] = ''
        _refresh_state['stage'] = '启动'

    def worker():
        try:
            log(f'[AUTO] 自动刷新开始: {reason}')
            # Step 0: 导出 TR3 复审报表（可选；token 失效时失败也不影响主流程）
            _refresh_state['stage'] = 'TR3 报表导出'
            try:
                r0 = subprocess.run([AUTO_PYTHON, TR3_SCRIPT],
                                    capture_output=True, text=True, timeout=300,
                                    cwd=os.path.dirname(TR3_SCRIPT))
                if r0.returncode == 0:
                    log(f'[AUTO] TR3 导出完成: {(r0.stdout or "")[-200:]}')
                else:
                    log(f'[AUTO] TR3 导出跳过(不影响主流程): {(r0.stderr or r0.stdout or "")[-300:]}')
            except Exception as e:
                log(f'[AUTO] TR3 导出异常(已忽略): {e}')
            # Step 1: 导出最新报表（API 优先：新责任人口径 combinename + 绕开深分页故障；
            # Skill C 页面导出仅作兜底，其硬编码 claims 会过期）
            _refresh_state['stage'] = 'API 导出'
            log('[AUTO] 执行 API 导出（新口径优先）...')
            api_exported = False
            api_script = os.path.join(WEB_ROOT, 'export_via_api.py')
            try:
                r1a = subprocess.run([AUTO_PYTHON, api_script],
                                     capture_output=True, text=True, timeout=300,
                                     cwd=WEB_ROOT)
                if r1a.returncode == 0:
                    api_exported = True
                    log(f'[AUTO] API 导出成功: {(r1a.stdout or "")[-200:]}')
                else:
                    log(f'[AUTO] API 导出失败: {(r1a.stderr or r1a.stdout or "")[-300:]}')
            except Exception as e:
                log(f'[AUTO] API 导出异常: {e}')
            if not api_exported:
                _refresh_state['stage'] = 'Skill C 导出'
                log('[AUTO] 兜底执行 Skill C 导出...')
                r1 = subprocess.run([AUTO_PYTHON, EXPORT_SCRIPT],
                                    capture_output=True, text=True, timeout=600,
                                    cwd=os.path.dirname(EXPORT_SCRIPT))
                if r1.returncode != 0:
                    log(f'[AUTO] Skill C 失败: {(r1.stderr or r1.stdout or "")[-500:]}')
                else:
                    log(f'[AUTO] Skill C 完成: {(r1.stdout or "")[-300:]}')
            # Step 1.5: 校验最新报表真伪；伪 xlsx（服务端错误 JSON）隔离后再兜底一次
            valid = _validate_latest_report()
            if not api_exported and (valid is None or os.path.basename(valid).find(
                    datetime.now().strftime('%Y%m%d')) == -1):
                # 今天的报表缺失或全部无效 → 再尝试一次 API 导出
                _refresh_state['stage'] = 'API 兜底导出'
                log('[AUTO] 无当日有效报表，再次执行 API 兜底导出...')
                try:
                    r1b = subprocess.run([AUTO_PYTHON, api_script],
                                         capture_output=True, text=True, timeout=300,
                                         cwd=WEB_ROOT)
                    if r1b.returncode == 0:
                        log(f'[AUTO] API 兜底成功: {(r1b.stdout or "")[-200:]}')
                    else:
                        log(f'[AUTO] API 兜底失败: {(r1b.stderr or r1b.stdout or "")[-400:]}')
                except Exception as e:
                    log(f'[AUTO] API 兜底异常: {e}')
            # Step 2: Skill K 生成看板
            _refresh_state['stage'] = 'Skill K 生成看板'
            log('[AUTO] 执行 Skill K 生成...')
            r2 = subprocess.run([AUTO_PYTHON, GEN_SCRIPT],
                                capture_output=True, text=True, timeout=600,
                                cwd=os.path.dirname(GEN_SCRIPT))
            if r2.returncode != 0:
                _refresh_state['result'] = f'Skill K 失败: {(r2.stderr or r2.stdout or "")[-500:]}'
                log(f'[AUTO] Skill K 失败: {(r2.stderr or "")[-500:]}')
            else:
                _refresh_state['result'] = 'ok'
                log('[AUTO] Skill K 完成，看板已更新')
            _refresh_state['stage'] = ''
        except Exception as e:
            _refresh_state['result'] = f'自动刷新异常: {e}'
            log(f'[AUTO] 自动刷新异常: {traceback.format_exc()}')
        finally:
            _refresh_state['running'] = False
            _refresh_state['last_finish'] = datetime.now().isoformat()

    threading.Thread(target=worker, daemon=True).start()


def maybe_auto_refresh():
    """页面请求时检查是否需要自动刷新，需要则后台触发 Skill C + Skill K"""
    today = datetime.now().strftime('%Y%m%d')
    try:
        latest_date, latest_mtime = _latest_report_info()
        idx_path = os.path.join(WEB_ROOT, 'index.html')
        idx_mtime = os.path.getmtime(idx_path) if os.path.exists(idx_path) else 0
        stale = False
        if not latest_date:
            stale = True  # 尚无报表 → 先导出
        elif latest_date != today:
            stale = True  # 最新报表不是今天 → 需重新导出+生成
        elif idx_mtime < latest_mtime:
            stale = True  # 报表比看板新 → 需重新生成
        if not stale:
            return
        # 冷却期检查
        last = _refresh_state['last_start']
        if last:
            last_dt = datetime.fromisoformat(last)
            if (datetime.now() - last_dt).total_seconds() < AUTO_COOLDOWN_SEC:
                log(f'[AUTO] 冷却期内跳过 (上次 {last})')
                return
        _run_auto_refresh(f'最新报表={latest_date or "无"} 今天={today} 看板mtime={int(idx_mtime)} 报表mtime={int(latest_mtime)}')
    except Exception as e:
        log(f'[AUTO] 刷新检查异常: {e}')


# ── HTTP Server ──

class RefreshHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == '/api/refresh':
            self.handle_refresh()
        elif path == '/api/status':
            self.serve_json(_refresh_state)
        elif path == '/':
            maybe_auto_refresh()
            self.serve_static('index.html')
        else:
            # 去除前导 / 后尝试查找文件
            fname = path.lstrip('/')
            self.serve_static(fname)

    def serve_json(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json;charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(data)

    def serve_static(self, filename):
        filepath = os.path.join(WEB_ROOT, filename)
        if not os.path.isfile(filepath):
            self.send_error(404)
            return
        ext = os.path.splitext(filename)[1].lower()
        mime = {
            '.html': 'text/html;charset=utf-8',
            '.js': 'application/javascript',
            '.css': 'text/css',
            '.png': 'image/png',
            '.jpg': 'image/jpeg',
            '.svg': 'image/svg+xml',
        }.get(ext, 'application/octet-stream')
        with open(filepath, 'rb') as f:
            data = f.read()
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Access-Control-Allow-Origin', '*')
        # 禁止缓存，避免浏览器使用旧版 index.html（刷新按钮逻辑变更后仍显示旧行为）
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.end_headers()
        self.wfile.write(data)

    def sse_send(self, event, data_dict):
        """发送SSE事件，忽略连接断开错误"""
        try:
            payload = json.dumps(data_dict, ensure_ascii=False)
            self.wfile.write(f'event: {event}\ndata: {payload}\n\n'.encode('utf-8'))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 客户端断开连接，忽略
            pass

    def handle_refresh(self):
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream;charset=utf-8')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'keep-alive')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
        except Exception:
            return  # 连响应头都发不出去，直接放弃

        try:
            # Step 1: 获取Token
            self.sse_send('progress', {'step': 1, 'msg': '正在连接PLM系统...', 'pct': 5})
            token = get_token()
            if not token:
                self.sse_send('error', {'msg': 'PLM登录已过期，请重新执行 nexgo-plm login'})
                return
            time.sleep(0.3)

            # Step 2: 获取人员分组
            self.sse_send('progress', {'step': 2, 'msg': '正在获取人员分组...', 'pct': 15})
            p2g = fetch_personnel(token)
            time.sleep(0.2)

            # Step 3: 获取缺陷报表
            self.sse_send('progress', {'step': 3, 'msg': '正在下载产品缺陷报表...', 'pct': 30})
            defect_items = fetch_defect_data(token)
            time.sleep(0.2)

            # Step 4: 解析数据
            self.sse_send('progress', {'step': 4, 'msg': '正在解析报表数据...', 'pct': 50})
            df = items_to_df(defect_items)
            log(f'解析完成: {len(df)}行, {len(df.columns)}列')
            time.sleep(0.2)

            # Step 5: 计算KPI
            self.sse_send('progress', {'step': 5, 'msg': '正在计算KPI指标...', 'pct': 70})
            data = build_dashboard_data(df, p2g)
            time.sleep(0.2)

            # Step 6: 完成
            self.sse_send('progress', {'step': 6, 'msg': '数据更新完成，正在刷新看板...', 'pct': 95})
            time.sleep(0.3)

            self.sse_send('complete', {'data': data, 'total_rows': len(df)})
            _refresh_state['last_api_finish'] = datetime.now().isoformat()
            log('刷新完成')
            # 落盘：API 取到的是 PLM 实时数据，磁盘上的 index.html 快照必然落后，
            # 因此这里不走「数据是否过期 / 冷却期」判断，直接后台强制落盘。
            # （_run_auto_refresh 内部有锁，重复点击会自动跳过）
            try:
                threading.Thread(target=_run_auto_refresh, args=('api-refresh 手动刷新落盘',), daemon=True).start()
                log('[API] 已触发后台落盘（导出Excel + 重新生成看板）')
            except Exception as e:
                log(f'[API] 落盘任务启动失败: {e}')

        except Exception as e:
            log(f'刷新失败: {traceback.format_exc()}')
            self.sse_send('error', {'msg': f'刷新失败: {str(e)}'})

    def log_message(self, format, *args):
        log(f'HTTP {args[0]} {args[1]}')


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    server = HTTPServer(('0.0.0.0', port), RefreshHandler)
    log(f'PLM看板后端服务启动: http://0.0.0.0:{port}')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
        log('服务停止')

if __name__ == '__main__':
    main()
