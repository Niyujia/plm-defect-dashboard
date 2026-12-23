"""
UN10 互动式缺陷看板生成器 - 三栏设计
栏1: 缺陷总览 (KPI卡片)
栏2: 各组缺陷统计 (柱状图+组别列表)  
栏3: 修复率关闭率走势 (趋势图)
数据公式遵循 Skill A
"""
import pandas as pd
import os
import re
import json
import shutil
import requests
import sqlite3
from datetime import datetime, timedelta
from collections import OrderedDict

# ==================== Skill A 配置 ====================
TARGET_MODELS = ['UN10', 'UN10R', 'UN10P', 'UN10RS']
EXCLUDE_STATUS = ['测试审核不通过关闭', '已修复待验证', '已关闭', '评审关闭']
# 负责人走势/未修复口径：把「已解决/已取消」也视为已关闭类，与「缺陷总览」KPI 的未修复数完全一致
PERSON_EXCLUDE_STATUS = ['测试审核不通过关闭', '已修复待验证', '已关闭', '评审关闭', '已解决', '已取消']

# ==================== PLM API 配置 ====================
PLM_REPORT_URL = 'https://plm.xgd.com/jmreport/show'
PLM_REPORT_ID = '1221266680132403200'
PLM_SESSION_DB = os.path.expanduser('~/.nexgo-plm/nexgo-plm.db')

def _get_plm_token():
    """从 nexgo-plm 会话数据库中读取 access_token"""
    try:
        conn = sqlite3.connect(PLM_SESSION_DB)
        cur = conn.cursor()
        cur.execute('SELECT access_token FROM auth_session WHERE id=1')
        row = cur.fetchone()
        conn.close()
        if row:
            return row[0]
    except Exception as e:
        _log(f'[WARN] 读取PLM会话失败: {e}')
    return None

def _fetch_plm_personnel():
    """从PLM报表接口获取实时人员分组数据，返回 person→group 字典"""
    token = _get_plm_token()
    if not token:
        _log('[ERROR] 无法获取PLM token，请先通过 nexgo-plm login 登录')
        return None
    
    try:
        resp = requests.post(PLM_REPORT_URL, json={
            'id': PLM_REPORT_ID,
            'apiUrl': '',
            'params': json.dumps({'pageSize': 1000})
        }, headers={
            'Content-Type': 'application/json;charset=UTF-8',
            'X-Access-Token': token,
            'token': token
        }, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        user_list = data['result']['dataList']['PLMUserAndDeptDetail']['list']
        
        person_to_group = {}
        for u in user_list:
            name = str(u.get('username', '')).strip()
            dept = str(u.get('userdept', '')).strip()
            isforbid = str(u.get('isforbid', ''))
            if name and name != 'nan' and dept and dept != 'nan' and isforbid == '正常使用':
                person_to_group[name] = dept
        
        _log(f'[INFO] PLM API 获取人员: {len(user_list)}条, 有效映射: {len(person_to_group)}人')
        return person_to_group
    except Exception as e:
        _log(f'[ERROR] PLM API 请求失败: {e}')
        return None

# 颜色调色板（自动循环分配）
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

# ==================== 动态加载人员分组 ====================
_personnel_cache = None  # 缓存，避免重复读取

def _load_personnel():
    """从PLM API实时获取人员分组，返回 (person_to_group, GROUPS, ANDROID_GROUPS, GROUP_COLORS)"""
    global _personnel_cache
    if _personnel_cache:
        return _personnel_cache
    
    person_to_group = _fetch_plm_personnel()
    if person_to_group is None or len(person_to_group) == 0:
        _log('[WARN] PLM API获取失败，回退到默认分组')
        return _fallback_groups()
    
    try:
        # 构建 GROUPS: {group: [members]}
        from collections import defaultdict
        group_members = defaultdict(list)
        for person, group in person_to_group.items():
            if person not in group_members[group]:
                group_members[group].append(person)
        
        # 转为列表，安卓组排在前面
        GROUPS_dynamic = []
        android_prefixes = ['安卓', 'Android']
        android_groups_list = []
        other_groups = []
        for gname, members in sorted(group_members.items(), key=lambda x: -len(x[1])):
            if any(gname.startswith(p) for p in android_prefixes):
                android_groups_list.append((gname, members))
            else:
                other_groups.append((gname, members))
        GROUPS_dynamic = android_groups_list + other_groups
        
        ANDROID_GROUPS_dynamic = [g for g, _ in android_groups_list]
        
        # 动态生成颜色
        GROUP_COLORS_dynamic = {}
        for i, (gname, _) in enumerate(GROUPS_dynamic):
            GROUP_COLORS_dynamic[gname] = _COLOR_PALETTE[i % len(_COLOR_PALETTE)]
        
        _personnel_cache = (person_to_group, GROUPS_dynamic, ANDROID_GROUPS_dynamic, GROUP_COLORS_dynamic)
        _log(f'[INFO] 人员分组加载完成: {len(person_to_group)}人, {len(GROUPS_dynamic)}组')
        return _personnel_cache
    except Exception as e:
        _log(f'[ERROR] 处理PLM数据失败: {e}，回退到默认分组')
        return _fallback_groups()

def _fallback_groups():
    """默认分组（人员分组表不可用时）"""
    GROUPS_fb = [
        ('安卓组', ['龚棕塘', '路江飞', '刘泽祥', '彭浩', '黄彬', '唐朝']),
        ('结构组', ['夏小平', '赵林立', '杨炎月']),
    ]
    ANDROID_fb = ['安卓组']
    COLORS_fb = {g: _COLOR_PALETTE[i % len(_COLOR_PALETTE)] for i, (g, _) in enumerate(GROUPS_fb)}
    return ({}, GROUPS_fb, ANDROID_fb, COLORS_fb)

# 模块导入时加载（惰性）
def _personnel_data():
    p2g, groups, android, colors = _load_personnel()
    return p2g, groups, android, colors

# 兼容原有全局变量访问：GROUPS, ANDROID_GROUPS, GROUP_COLORS 在模块内替换为函数调用
REMOTE_DIR = r'F:/UN10/PVT/缺陷'
WORK_DIR = os.path.dirname(os.path.abspath(__file__))
DEFECT_DIR = os.path.join(WORK_DIR, 'data')

# 日志
LOG_FILE = os.path.join(WORK_DIR, 'generate_dashboard.log')

def _log(msg):
    """写入日志到本地文件"""
    ts = datetime.now().strftime('%H:%M:%S')
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f'[{ts}] {msg}\n')
    except Exception:
        pass  # 日志写失败也不阻塞

def _log_reset():
    """清空上次日志"""
    try:
        open(LOG_FILE, 'w', encoding='utf-8').close()
    except Exception:
        pass
    _log('=== 启动看板生成器 ===')


def sync_data():
    """从远程目录同步最新报表到本地工作区，解决沙箱拦截问题"""
    os.makedirs(DEFECT_DIR, exist_ok=True)
    _log(f'[SYNC] 从 {REMOTE_DIR} 同步数据到 {DEFECT_DIR}')

    # 扫描远程目录
    remote_files = [f for f in os.listdir(REMOTE_DIR)
                    if '产品问题报表' in f and f.endswith('.xlsx')
                    and '_plm' not in f
                    and not f.startswith('~')
                    and not any(kw in f for kw in ['梳理表', '统计', '关闭率', '清单', '类型', '严重'])]

    # 按日期取最近 5 个日期
    date_files = {}
    for f in remote_files:
        m = re.search(r'(\d{8})', f)
        if m:
            d = m.group(1)
            if d not in date_files or file_sort_key(f) > file_sort_key(date_files[d]):
                date_files[d] = f
    recent_dates = sorted(date_files.keys(), reverse=True)[:15]

    # 同步文件
    synced = 0
    for d in recent_dates:
        src = os.path.join(REMOTE_DIR, date_files[d])
        dst = os.path.join(DEFECT_DIR, date_files[d])
        if not os.path.exists(dst) or os.path.getmtime(src) > os.path.getmtime(dst):
            shutil.copy2(src, dst)
            synced += 1
    _log(f'[SYNC] 同步完成: {synced} 个文件，日期范围 {recent_dates[-1] if recent_dates else "N/A"} ~ {recent_dates[0] if recent_dates else "N/A"}')


def _match_person(df, person):
    exact = df['流程未执行人'] == person
    contains = df['流程未执行人'].str.contains(r'(?:^|,)' + person + r'(?:,|$)', na=False)
    return df[exact | contains]


def get_group_for_person(person_str):
    """从人员分组表查找该人员所属部门"""
    if pd.isna(person_str):
        return '未分配'
    p2g, _, _, _ = _personnel_data()
    if not p2g:  # 回退到旧逻辑
        return '未分配'
    # 按规范化后的责任人顺序，匹配第一个有分组的人
    for p in split_owners(person_str):
        if p in p2g:
            return p2g[p]
    return '未分配'


def file_sort_key(fname):
    """从文件名提取日期+序号用于排序，兼容含空格、下划线、中划线等分隔符"""
    m = re.search(r'(\d{8})[\s\-_]?(\d{2})?', fname)
    if m:
        return m.group(1) + (m.group(2) if m.group(2) else '99')
    return '0000000099'


def load_latest_file():
    """加载目录下最新的产品问题报表文件，按文件修改时间排序确保取到最新"""
    try:
        all_files = os.listdir(DEFECT_DIR)
        files = [f for f in all_files
                 if '产品问题报表' in f and f.endswith('.xlsx')
                 and '_plm' not in f
                 and not f.startswith('~')
                 and not any(kw in f for kw in ['梳理表', '统计', '关闭率', '清单', '类型', '严重'])]
        
        if not files:
            _log(f'[WARN] 未在 {DEFECT_DIR} 找到符合条件的报表文件')
            return None

        # 优先按文件修改时间排序（最可靠），文件名排序作为辅助
        files.sort(key=lambda f: (os.path.getmtime(os.path.join(DEFECT_DIR, f)), file_sort_key(f)), reverse=True)
        latest_file = files[0]
        _log(f'[INFO] 命中最新文件: {latest_file} (mtime={os.path.getmtime(os.path.join(DEFECT_DIR, latest_file))})')
        return os.path.join(DEFECT_DIR, latest_file)
    except Exception as e:
        _log(f'[ERROR] 加载最新文件出错: {e}')
        return None


def load_file(filepath):
    df = pd.read_excel(filepath, sheet_name=0)
    # 不再按 TARGET_MODELS 过滤，保留全部机型
    return df


def calc_overview(df):
    # 缺陷总数剔除"测试审核不通过关闭"和"已取消"
    total_df = df[~df['问题状态'].isin(['测试审核不通过关闭', '已取消'])]
    total = len(total_df)
    # 已关闭 + 评审关闭 + 已解决
    closed_review = len(total_df[total_df['问题状态'].isin(['已关闭', '评审关闭', '已解决'])])
    # 已修复待验证
    to_verify = len(total_df[total_df['问题状态'] == '已修复待验证'])
    # 未修复 = 总数 - 已关闭 - 评审关闭 - 已解决 - 已修复待验证
    unrepaired = total - closed_review - to_verify
    # 修复率 = (已关闭 + 评审关闭 + 已解决 + 已修复待验证) / 总数
    fixed = closed_review + to_verify
    fix_rate = round(fixed / total * 100, 1) if total > 0 else 0
    # 关闭率 = (已关闭 + 评审关闭 + 已解决) / 总数
    close_rate = round(closed_review / total * 100, 1) if total > 0 else 0
    return {
        'total': int(total), 'unrepaired': int(unrepaired),
        'closed_review': int(closed_review), 'to_verify': int(to_verify),
        'fix_rate': fix_rate, 'close_rate': close_rate
    }


_OWNER_SPLIT = re.compile(r'[,，、;；]')


def split_owners(person_str):
    """拆分责任人，去空格、去同名重复（如「邓延军,邓延军」→['邓延军']）"""
    if person_str is None:
        return []
    s = str(person_str).strip()
    if s.lower() in ('nan', 'none', 'nat', ''):
        return []
    out = []
    for x in _OWNER_SPLIT.split(s):
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


_DIRTY_OWNERS = []


def _disp_person(v):
    """显示用责任人原文：空/nan → 未分配，其余原样（仅去首尾空格）"""
    s = str(v if v is not None else '').strip()
    if s.lower() in ('nan', 'none', 'nat', ''):
        return '未分配'
    return s


def build_details_list(df):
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
            # 显示：保留 PLM 原文（只去首尾空格），便于与 PLM 逐条对账
            # 计数：一律用 personKey = 第一个责任人（同名重复/多人协作都不重复计）
            'person': _disp_person(row.get('流程未执行人', '')),
            'personKey': (split_owners(row.get('流程未执行人', '')) or ['未分配'])[0],
            'model': str(row.get('机型', '')),
            'project': project,
            'status': str(row.get('问题状态', '')),
            'severity': str(row.get('严重程度', '')),
            'group': get_group_for_person(row.get('流程未执行人', '')),
            'round': normalize_round(row.get('测试轮数')),
            'rawRound': str(row.get('测试轮数', '')).strip(),
            'resolvePhase': str(row.get('计划解决阶段', '')),
            '_owners': split_owners(row.get('流程未执行人', '')),
        })
        _raw = [x.strip() for x in _OWNER_SPLIT.split(str(row.get('流程未执行人', '') or '')) if x.strip()]
        if len(set(_raw)) < len(_raw) and len(_raw) > 0:
            _DIRTY_OWNERS.append(('同名重复', str(row.get('问题编号', '')), str(row.get('流程未执行人', ''))))
        elif len(set(_raw)) > 1:
            _DIRTY_OWNERS.append(('多人协作', str(row.get('问题编号', '')), str(row.get('流程未执行人', ''))))
    _dup = [x for x in _DIRTY_OWNERS if x[0] == '同名重复']
    _multi = [x for x in _DIRTY_OWNERS if x[0] == '多人协作']
    if _dup:
        _log('[WARN] 责任人写成同名重复 %d 条（已在看板内去重，建议在 PLM 改单）：%s' % (len(_dup), _dup[:5]))
    if _multi:
        _log('[INFO] 多人协作（一行多责任人）%d 条，看板按第一个责任人计入个人数、按整条计入组数' % len(_multi))
    for it in items:
        it.pop('_owners', None)
    return items


def calc_group_stats(df):
    """按Skill A公式计算各组成员缺陷数量"""
    _, GROUPS_dyn, ANDROID_dyn, _ = _personnel_data()
    result = []
    for gname, members in GROUPS_dyn:
        member_masks = [_match_person(df, m) for m in members]
        d = pd.concat(member_masks).drop_duplicates()
        result.append({'group': gname, 'count': int(len(d))})
    android = sorted([r for r in result if r['group'] in ANDROID_dyn],
                     key=lambda x: ANDROID_dyn.index(x['group']))
    others = sorted([r for r in result if r['group'] not in ANDROID_dyn],
                    key=lambda x: -x['count'])
    return android + others


def build_group_details(df, group_name):
    """获取指定组（Skill A筛选后）的缺陷列表"""
    _, GROUPS_dyn, _, _ = _personnel_data()
    members = None
    for gname, mlist in GROUPS_dyn:
        if gname == group_name:
            members = mlist
            break
    if not members:
        return []
    member_masks = [_match_person(df, m) for m in members]
    filtered = pd.concat(member_masks).drop_duplicates()
    return build_details_list(filtered)


def _phase_series(df):
    """「计划解决阶段」列（缺失/空值统一归为「未填写」），用于阶段多选联动。"""
    if '计划解决阶段' in df.columns:
        s = df['计划解决阶段'].astype(str).str.strip()
        return s.where(~s.isin(['', 'nan', 'None', 'NaN', '-']), '未填写')
    return pd.Series(['未填写'] * len(df))


def collect_trend_data():
    files = [f for f in os.listdir(DEFECT_DIR)
             if '产品问题报表' in f and f.endswith('.xlsx')
             and '_plm' not in f
             and '梳理表' not in f and '统计' not in f and '关闭率' not in f
             and '清单' not in f and '类型' not in f and '严重' not in f and not f.startswith('~')]
    date_files = {}
    for f in files:
        m = re.search(r'(\d{8})', f)
        if m:
            d = m.group(1)
            if d not in date_files or file_sort_key(f) > file_sort_key(date_files[d]):
                date_files[d] = f
    # 取最近2周内有数据的日期
    cutoff = datetime.now() - timedelta(days=15)
    cutoff_str = cutoff.strftime('%Y%m%d')
    recent_dates = sorted([d for d in date_files.keys() if d >= cutoff_str], reverse=True)
    trend = []
    for date_str in sorted(recent_dates):
        fp = os.path.join(DEFECT_DIR, date_files[date_str])
        try:
            df_raw = pd.read_excel(fp, sheet_name=0)
            # 口径与「缺陷总览」KPI 一致：剔除 测试审核不通过关闭 / 已取消
            df = df_raw[~df_raw['问题状态'].isin(['测试审核不通过关闭', '已取消'])].copy()
            if len(df) == 0:
                continue
            all_total = len(df)
            all_closed = len(df[df['问题状态'].isin(['已关闭', '评审关闭', '已解决'])])
            all_to_verify = len(df[df['问题状态'] == '已修复待验证'])
            all_fix = round((all_closed + all_to_verify) / all_total * 100, 1)
            all_close = round(all_closed / all_total * 100, 1)
            # 按机型聚合
            model_data = {}
            for model_name, grp in df.groupby('机型'):
                m_total = len(grp)
                m_closed = len(grp[grp['问题状态'].isin(['已关闭', '评审关闭', '已解决'])])
                m_to_verify = len(grp[grp['问题状态'] == '已修复待验证'])
                model_data[str(model_name)] = {
                    't': int(m_total), 'c': int(m_closed), 'v': int(m_to_verify)
                }
            # 按「计划解决阶段 × 机型」聚合（供前端阶段多选联动走势）
            df['_phase'] = _phase_series(df)
            phase_data = {}
            for (ph, model_name), grp in df.groupby(['_phase', '机型']):
                phase_data.setdefault(str(ph), {})[str(model_name)] = {
                    't': int(len(grp)),
                    'c': int(len(grp[grp['问题状态'].isin(['已关闭', '评审关闭', '已解决'])])),
                    'v': int(len(grp[grp['问题状态'] == '已修复待验证'])),
                }
            dt = datetime.strptime(date_str, '%Y%m%d')
            trend.append({
                'date': date_str, 'label': dt.strftime('%m/%d'),
                'all_total': int(all_total), 'all_fix': all_fix, 'all_close': all_close,
                'md': model_data, 'pd': phase_data,
            })
        except Exception as e:
            _log(f'[WARN] 跳过 {date_files[date_str]}: {e}')
    return trend


def _sev_key(val):
    """缺陷等级分类：致命/严重→严重；建议→优化建议；其余→一般"""
    s = str(val) if val is not None else ''
    if '致命' in s or '严重' in s:
        return '严重'
    if '建议' in s:
        return '优化建议'
    return '一般'


def collect_person_trend():
    """统计最近5个【连续自然日】中每个责任人(流程未执行人)的未修复缺陷数量，按机型 + 所属项目细分。

    口径：全部机型，剔除 EXCLUDE_STATUS（测试审核不通过关闭/已修复待验证/已关闭/评审关闭）。
    同一行多个责任人（逗号分隔）分别计入。无报表的自然日按 0 计，保证日期与数值严格对齐。
    返回:
    {'dates': [{'date': '20260729', 'label': '07/29'}, ...],
     'byModel': {'UN10': {'张三': [3,4,2,1,0], ...}, ...},
     'bySevModel': {'UN10': {'张三': {'严重': [...], '一般': [...], '优化建议': [...]}}, ...},
     'byProjectModel': {'项目A': {'UN10': {'张三': [..]}, ...}, ...},        # 项目→机型→人（供按项目精确过滤）
     'bySevProjectModel': {'项目A': {'UN10': {'张三': {'严重': [..]}}}, ...}}
    """
    files = [f for f in os.listdir(DEFECT_DIR)
             if '产品问题报表' in f and f.endswith('.xlsx')
             and '_plm' not in f
             and '梳理表' not in f and '统计' not in f and '关闭率' not in f
             and '清单' not in f and '类型' not in f and '严重' not in f and not f.startswith('~')]
    date_files = {}
    for f in files:
        m = re.search(r'(\d{8})', f)
        if m:
            d = m.group(1)
            if d not in date_files or file_sort_key(f) > file_sort_key(date_files[d]):
                date_files[d] = f

    # 以最新报表日期为基准，取最近 5 个【连续自然日】（无报表的日子计 0）
    latest_date = sorted(date_files.keys())[-1] if date_files else datetime.now().strftime('%Y%m%d')
    base = datetime.strptime(latest_date, '%Y%m%d')
    recent_dates = [(base - timedelta(days=i)).strftime('%Y%m%d') for i in range(4, -1, -1)]

    dates_meta = []
    day_counts = {}       # date_str -> {(project, model, person, phase): count}
    day_sev_counts = {}   # date_str -> {(project, model, person, sev, phase): count}
    day_group_counts = {} # date_str -> {(project, model, group, phase): count}（缺陷级，按组去重）

    # —— 阶段1：按日期收集（无报表日跳过，后续统一按 0 填充）——
    for date_str in recent_dates:
        dt = datetime.strptime(date_str, '%Y%m%d')
        dates_meta.append({'date': date_str, 'label': dt.strftime('%m/%d')})
        if date_str not in date_files:
            continue
        fp = os.path.join(DEFECT_DIR, date_files[date_str])
        try:
            df_raw = pd.read_excel(fp, sheet_name=0)
            # 统计全部机型（不限于 UN10 系列），仅剔除关闭类状态（含已解决/已取消，与 KPI 未修复同口径）
            df = df_raw[~df_raw['问题状态'].isin(PERSON_EXCLUDE_STATUS)].copy()
            if len(df) == 0:
                continue
            df = df[df['机型'].notna()]
            df['_model'] = df['机型'].astype(str).str.strip()
            # 所属项目（空 → 未指定）
            if '所属项目' in df.columns:
                df['_project'] = df['所属项目'].astype(str).str.strip()
                df.loc[df['_project'].isin(['nan', 'NaN', 'None', '']), '_project'] = '未指定'
            else:
                df['_project'] = '未指定'
            df['_phase'] = _phase_series(df)
            df = df[(df['_model'] != 'nan') & (df['_model'] != '')]
            # 组维度：与「各组未修复缺陷分布」同口径（取第一个有分组的人所属部门，整条缺陷计一次）
            # 责任人缺失的记录也归「未分配」，保证组合计 = KPI 未修复数
            p2g = _personnel_data()[0] or {}
            df['_grp'] = df['流程未执行人'].astype(str).str.split(',').str[0].str.strip().map(
                lambda x: p2g.get(x, '未分配'))
            day_group_counts[date_str] = {
                (p_, m_, g_, ph_): int(c_)
                for (p_, m_, g_, ph_), c_ in df.groupby(['_project', '_model', '_grp', '_phase']).size().items()
            }
            # 人员维度：取「流程未执行人」第一个名字（主责人），与「各组未修复缺陷分布」同口径
            # ——多人协同时不再给每个协办人都 +1，保证 各人合计 = 组合计 = KPI 未修复
            df['_person'] = df['流程未执行人'].astype(str).str.split(',').str[0].str.strip()
            # 责任人缺失的记录也保留，归入「未分配」，保证 各人合计 = 组合计 = KPI 未修复
            df['_person'] = df['_person'].fillna('未分配')
            df.loc[df['_person'].isin(['', 'nan', 'None', 'NaN']), '_person'] = '未分配'
            if len(df) == 0:
                continue
            day_counts[date_str] = {
                (p_, m_, n_, ph_): int(c_)
                for (p_, m_, n_, ph_), c_ in df.groupby(['_project', '_model', '_person', '_phase']).size().items()
            }
            df['_sev'] = df['严重程度'].apply(_sev_key)
            day_sev_counts[date_str] = {
                (p_, m_, n_, s_, ph_): int(c_)
                for (p_, m_, n_, s_, ph_), c_ in df.groupby(['_project', '_model', '_person', '_sev', '_phase']).size().items()
            }
        except Exception as e:
            _log(f'[WARN] 跳过 {date_files[date_str]}: {e}')

    # —— 阶段2：按 (阶段,项目,机型,人) 全集逐列取值（缺失=0），保证与 dates 严格等长 ——
    all_keys = set()
    for d in day_counts.values():
        all_keys |= set(d.keys())

    by_model = {}
    by_project_model = {}
    by_phase_model = {}
    by_phase_project_model = {}
    for (proj, model, person, ph) in all_keys:
        arr = [day_counts.get(ds, {}).get((proj, model, person, ph), 0) for ds in recent_dates]
        by_phase_project_model.setdefault(ph, {}).setdefault(proj, {}).setdefault(model, {})[person] = arr[:]
        _phm = by_phase_model.setdefault(ph, {}).setdefault(model, {}).get(person)
        if _phm is None:
            by_phase_model[ph][model][person] = arr[:]
        else:
            for i, v in enumerate(arr):
                _phm[i] += v
        pm_slot = by_project_model.setdefault(proj, {}).setdefault(model, {}).get(person)
        if pm_slot is None:
            by_project_model[proj][model][person] = arr[:]
        else:
            for i, v in enumerate(arr):
                pm_slot[i] += v
        m_slot = by_model.setdefault(model, {}).get(person)
        if m_slot is None:
            by_model[model][person] = arr[:]
        else:
            for i, v in enumerate(arr):
                m_slot[i] += v

    all_sev_keys = set()
    for d in day_sev_counts.values():
        all_sev_keys |= set(d.keys())

    by_sev_model = {}
    by_sev_project_model = {}
    by_phase_sev_model = {}
    by_phase_sev_project_model = {}
    for (proj, model, person, sev, ph) in all_sev_keys:
        arr = [day_sev_counts.get(ds, {}).get((proj, model, person, sev, ph), 0) for ds in recent_dates]
        by_phase_sev_project_model.setdefault(ph, {}).setdefault(proj, {}).setdefault(model, {}).setdefault(person, {})[sev] = arr[:]
        _phs = by_phase_sev_model.setdefault(ph, {}).setdefault(model, {}).setdefault(person, {})
        _phs_slot = _phs.get(sev)
        if _phs_slot is None:
            _phs[sev] = arr[:]
        else:
            for i, v in enumerate(arr):
                _phs_slot[i] += v
        sp = by_sev_project_model.setdefault(proj, {}).setdefault(model, {}).setdefault(person, {})
        s1 = sp.get(sev)
        if s1 is None:
            sp[sev] = arr[:]
        else:
            for i, v in enumerate(arr):
                s1[i] += v
        sm = by_sev_model.setdefault(model, {}).setdefault(person, {})
        s2 = sm.get(sev)
        if s2 is None:
            sm[sev] = arr[:]
        else:
            for i, v in enumerate(arr):
                s2[i] += v

    # 补全三个严重程度维度（保持与 dates 等长）
    for model in by_sev_model:
        for person in by_sev_model[model]:
            for sev in ('严重', '一般', '优化建议'):
                by_sev_model[model][person].setdefault(sev, [0] * len(recent_dates))
    for proj in by_sev_project_model:
        for model in by_sev_project_model[proj]:
            for person in by_sev_project_model[proj][model]:
                for sev in ('严重', '一般', '优化建议'):
                    by_sev_project_model[proj][model][person].setdefault(sev, [0] * len(recent_dates))
    for ph in by_phase_sev_model:
        for model in by_phase_sev_model[ph]:
            for person in by_phase_sev_model[ph][model]:
                for sev in ('严重', '一般', '优化建议'):
                    by_phase_sev_model[ph][model][person].setdefault(sev, [0] * len(recent_dates))
    for ph in by_phase_sev_project_model:
        for proj in by_phase_sev_project_model[ph]:
            for model in by_phase_sev_project_model[ph][proj]:
                for person in by_phase_sev_project_model[ph][proj][model]:
                    for sev in ('严重', '一般', '优化建议'):
                        by_phase_sev_project_model[ph][proj][model][person].setdefault(sev, [0] * len(recent_dates))

    # —— 组维度（缺陷级，整条缺陷只计一次；口径与「各组未修复缺陷分布」一致）——
    all_group_keys = set()
    for d in day_group_counts.values():
        all_group_keys |= set(d.keys())
    by_group_model = {}
    by_project_group_model = {}
    by_phase_group_model = {}
    by_phase_project_group_model = {}
    for (proj, model, grp, ph) in all_group_keys:
        arr = [day_group_counts.get(ds, {}).get((proj, model, grp, ph), 0) for ds in recent_dates]
        by_phase_project_group_model.setdefault(ph, {}).setdefault(proj, {}).setdefault(model, {})[grp] = arr[:]
        _phg = by_phase_group_model.setdefault(ph, {}).setdefault(model, {})
        _phg_slot = _phg.get(grp)
        if _phg_slot is None:
            _phg[grp] = arr[:]
        else:
            for i, v in enumerate(arr):
                _phg_slot[i] += v
        for bucket, key_path in ((by_project_group_model, (proj, model)), (by_group_model, (model,))):
            dct = bucket
            for k in key_path:
                dct = dct.setdefault(k, {})
            slot = dct.get(grp)
            if slot is None:
                dct[grp] = arr[:]
            else:
                for i, v in enumerate(arr):
                    slot[i] += v

    # —— 自检：同一人「按人日汇总」与「按严重程度汇总」最新一天必须相等（表 vs 图）——
    def _last(a):
        return (a or [0] * len(recent_dates))[-1]

    def _sev_last(pc):
        return sum(_last((pc or {}).get(k)) for k in ('严重', '一般', '优化建议'))

    _mismatch = []
    for _model in set(by_model) | set(by_sev_model):
        _a, _b = by_model.get(_model, {}), by_sev_model.get(_model, {})
        for _p in set(_a) | set(_b):
            if _last(_a.get(_p)) != _sev_last(_b.get(_p)):
                _mismatch.append(('机型', _model, _p, _last(_a.get(_p)), _sev_last(_b.get(_p))))
    for _ph in set(by_phase_model) | set(by_phase_sev_model):
        for _model in set(by_phase_model.get(_ph, {})) | set(by_phase_sev_model.get(_ph, {})):
            _a = by_phase_model.get(_ph, {}).get(_model, {})
            _b = by_phase_sev_model.get(_ph, {}).get(_model, {})
            for _p in set(_a) | set(_b):
                if _last(_a.get(_p)) != _sev_last(_b.get(_p)):
                    _mismatch.append(('阶段' + str(_ph), _model, _p, _last(_a.get(_p)), _sev_last(_b.get(_p))))
    for _ph in set(by_phase_model) | set(by_phase_group_model):
        for _model in set(by_phase_model.get(_ph, {})) | set(by_phase_group_model.get(_ph, {})):
            _psum = sum(_last(v) for v in by_phase_model.get(_ph, {}).get(_model, {}).values())
            _gsum = sum(_last(v) for v in by_phase_group_model.get(_ph, {}).get(_model, {}).values())
            if _psum != _gsum:
                _mismatch.append(('阶段组维度' + str(_ph), _model, '按人合计', _psum, _gsum))
    if _mismatch:
        _log('[WARN] 负责人表与柱状图口径不一致 %d 处，例：%s' % (len(_mismatch), _mismatch[:5]))
    else:
        _log('[OK] 负责人表与柱状图口径一致（机型/阶段维度，最新一天）')

    _log(f'[INFO] 负责人走势: {len(dates_meta)} 个日期, {len(by_model)} 个机型, '
         f'{len(by_project_model)} 个项目维度, {len(by_phase_model)} 个计划解决阶段, '
         f'{len(by_group_model)} 个分组维度')
    return {'dates': dates_meta, 'byModel': by_model, 'bySevModel': by_sev_model,
            'byProjectModel': by_project_model, 'bySevProjectModel': by_sev_project_model,
            'byPhaseModel': by_phase_model, 'byPhaseProjectModel': by_phase_project_model,
            'byPhaseSevModel': by_phase_sev_model, 'byPhaseSevProjectModel': by_phase_sev_project_model,
            'byGroupModel': by_group_model, 'byProjectGroupModel': by_project_group_model,
            'byPhaseGroupModel': by_phase_group_model,
            'byPhaseProjectGroupModel': by_phase_project_group_model}


def normalize_round(val):
    """归一化测试轮次：HV0.1/SV0.1/RV0.1 → V0.1"""
    if pd.isna(val) or str(val).strip() in ('', '-', '/', '无', 'V', ' '):
        return None
    s = str(val).strip()
    import re
    # TR 节点（兼容误写 VTR1 / TR 1）
    mt = re.match(r'^(?:V)?TR[ _-]?(\d)$', s, re.IGNORECASE)
    if mt:
        return 'TR' + mt.group(1)
    # 阶段关键词
    if s.upper() in ('EVT', 'DVT', 'PVT', 'LMT'):
        return s.upper()
    # 版本号：去 HV/SV/RV/DVT 前缀 + 去前导零规范化
    m = re.search(r'(?:HV|SV|RV|DVT)?[ _-]*(V?\d+\.\d+)', s, re.IGNORECASE)
    if m:
        v = m.group(1)
        if not v.startswith('V'):
            v = 'V' + v
        mm = re.match(r'^V(\d{1,2})\.(\d{1,2})$', v)
        if mm:
            return 'V%d.%d' % (int(mm.group(1)), int(mm.group(2)))
        return None
    # 纯数字版本
    m = re.search(r'V?(\d+\.\d+)', s)
    if m:
        return 'V' + m.group(1)
    # TR0-4 / TR0 / TR1
    m = re.search(r'^TR(\d+)$', s, re.IGNORECASE)
    if m:
        return 'TR' + m.group(1)
    # 其他阶段名
    phase_keywords = ['PVT', 'EVT', 'DVT', 'LMT']
    for kw in phase_keywords:
        if kw in s.upper():
            return kw
    return None


# 阶段映射: 以 TR 节点为界（与前端 roundPhaseOf 保持一致）
#   EVT = TR2 及之前；DVT = TR2 之后 ~ TR3；PVT = TR3 之后 ~ TR4；LMT = TR4 之后
#   时序 key：V0.1=10, TR1=13, TR2=15, V0.2=20, V0.3=30, V0.4=40, TR3=43,
#            V0.5=50, V0.6=60, TR4=63, V0.7=70 … V1.0=100 … V3.1=310
_TR_KEY = {'TR1': 13, 'TR2': 15, 'TR3': 43, 'TR4': 63}


def round_to_phase(normalized):
    """归一化轮次 → 阶段（以 TR 节点划界）"""
    if not normalized:
        return None
    s = str(normalized).strip()
    if s in ('EVT', 'DVT', 'PVT', 'LMT'):
        return s
    if s in _TR_KEY:
        k = _TR_KEY[s]
    else:
        m = re.match(r'^V(\d+)\.(\d+)', s)
        if not m:
            return 'LMT'
        k = int(m.group(1)) * 1000 + int(m.group(2)) * 10
    if k <= 15:
        return 'EVT'
    if k <= 43:
        return 'DVT'
    if k <= 63:
        return 'PVT'
    return 'LMT'


PHASE_ORDER = ['EVT', 'DVT', 'PVT', 'LMT']
PHASE_LABELS = {'EVT': 'EVT阶段', 'DVT': 'DVT阶段', 'PVT': 'PVT阶段', 'LMT': 'LMT阶段'}


def calc_phase_stats(df):
    """计算各阶段的缺陷数量分布，含严重程度"""
    counts = {}  # phase -> {'total': int, '严重': int, '一般': int, '优化建议': int}
    for _, row in df.iterrows():
        val = row.get('测试轮数')
        if pd.isna(val):
            continue
        normalized = normalize_round(val)
        if not normalized:
            continue
        # 映射到阶段（以 TR 节点划界）
        phase = round_to_phase(normalized)
        if not phase:
            continue
        if phase not in counts:
            counts[phase] = {'total': 0, '严重': 0, '一般': 0, '优化建议': 0}
        counts[phase]['total'] += 1
        sev = str(row.get('严重程度', ''))
        if '致命' in sev or '严重' in sev:
            counts[phase]['严重'] += 1
        elif '建议' in sev:
            counts[phase]['优化建议'] += 1
        else:
            counts[phase]['一般'] += 1
    result = []
    for p in PHASE_ORDER:
        if p in counts:
            c = counts[p]
            result.append({'phase': p, 'label': PHASE_LABELS[p], 'total': c['total'], 'severe': c['严重'], 'normal': c['一般'], 'suggestion': c['优化建议']})
    return result


TR_PHASES = ['TR1', 'TR2', 'TR3', 'TR4', '结项']
TR_TARGETS = {'TR2': 80, 'TR3': 90, 'TR4': 93, '结项': 95}
TR_DISPLAY = ['TR1', 'TR2', 'TR3', 'TR4', '结项']


def calc_tr_closure(df):
    """
    TR1 = 测试轮数为TR1的缺陷数量（P列）
    TR2 = TR1~TR2计划解决阶段总数（不扣除TR1轮次）
    TR3/TR4/结项 = 缺陷总览口径（全量剔除 测试审核不通过关闭）
    """
    df_clean = df[df['问题状态'] != '测试审核不通过关闭']
    tr1_total = sum(1 for _, r in df_clean.iterrows() if normalize_round(r.get('测试轮数')) == 'TR1')
    # 总览口径（TR3/TR4/结项共用）
    total_all = len(df_clean)
    closed_all = len(df_clean[df_clean['问题状态'].isin(['已关闭', '评审关闭', '已解决'])])
    rate_all = round(closed_all / total_all * 100, 1) if total_all > 0 else 0
    results = []
    for tr_name in TR_DISPLAY:
        if tr_name == 'TR1':
            results.append({'node': 'TR1', 'total': int(tr1_total), 'closed': 0, 'rate': 0, 'target': 0, 'phases': 'TR1(测试轮次)'})
            continue
        if tr_name == 'TR2':
            subset = df_clean[df_clean['计划解决阶段'].isin(['TR1', 'TR2'])]
            total = len(subset)
            closed = len(subset[subset['问题状态'].isin(['已关闭', '评审关闭'])])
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


# ==================== TR3 新增严重缺陷数据 ====================
TR3_FILE_PREFIX = 'TR3新增严重缺陷'
# 2024/2025 历史清单（表头不在第一行，单独解析）
TR3_HIST_PATHS = [
    r'D:\workbuddy\PLM缺陷看板\2024-2025年 TR3 新增严重问题列表.xlsx',
    os.path.join(DEFECT_DIR, '2024-2025年 TR3 新增严重问题列表.xlsx'),
]


def _load_tr3_history():
    """读取 2024/2025 历史 TR3 新增严重问题清单，返回 (items, 文件名)"""
    path = None
    for p in TR3_HIST_PATHS:
        try:
            if os.path.exists(p):
                path = p
                break
        except Exception:
            continue
    if not path:
        _log('[WARN] 未找到 2024-2025 历史 TR3 清单（栏目仅含当年数据）')
        return [], ''

    try:
        raw = pd.read_excel(path, sheet_name=0, header=None)
    except Exception as e:
        _log(f'[WARN] 读取历史 TR3 清单失败: {e}')
        return [], ''

    # 定位表头行（前 10 行内找「问题编号 / 问题简述」）
    hdr = None
    for i in range(min(10, len(raw))):
        vals = [str(v).strip() for v in raw.iloc[i].tolist()]
        if '问题编号' in vals or '问题简述' in vals:
            hdr = i
            break
    if hdr is None:
        _log('[WARN] 历史 TR3 清单未找到表头行，跳过')
        return [], ''

    body = raw.iloc[hdr + 1:].copy()
    body.columns = [str(v).strip() for v in raw.iloc[hdr].tolist()]
    body = body.fillna('')

    def _s(v):
        s = str(v).strip()
        return '' if s.lower() in ('nan', 'nat', 'none') else s

    items = []
    for _, r in body.iterrows():
        code = _s(r.get('问题编号', ''))
        name = _s(r.get('问题简述', ''))
        if not code and not name:
            continue
        date = _s(r.get('问题发生时间', ''))[:10]
        year = _s(r.get('年度', ''))[:4] or date[:4]
        proj = _s(r.get('项目', ''))
        items.append({
            'year': year or '未知',
            'seq': _s(r.get('序号', '')),
            'date': date,
            'project': proj,
            'releaseCode': '',
            'releaseName': proj,
            'creator': '',
            'createDate': '',
            'se': '',
            'issueCode': code,
            'issueName': name,
            'originDate': date,
            'level': _s(r.get('问题等级', '')),
            'tr3Type': _s(r.get('类型', '')),
            'type': _s(r.get('类型', '')),
            'domain': _s(r.get('责任领域', '')) or '未标注',
            'owner': _s(r.get('模块负责人', '')),
            'flag': '',
            'remark': '',
            'status': _s(r.get('状态', '')),
            'source': 'hist',
        })
    _log(f'[INFO] 历史 TR3 清单: {len(items)} 条 ← {os.path.basename(path)}')
    return items, os.path.basename(path)


def _find_latest_tr3_file():
    """查找最新的 TR3 新增严重缺陷报表（优先远程目录，其次本地工作区）"""
    import glob
    candidates = []
    for d in [REMOTE_DIR, DEFECT_DIR]:
        try:
            for f in glob.glob(os.path.join(d, TR3_FILE_PREFIX + '-*.xlsx')):
                if not os.path.basename(f).startswith('~'):
                    candidates.append(f)
        except Exception:
            pass
    if not candidates:
        return None
    return max(candidates, key=lambda f: os.path.getmtime(f))


def collect_tr3_data():
    """读取 TR3 新增严重缺陷报表（PLM 导出），返回结构化数据"""
    result = {
        'source': '', 'updateTime': '',
        'total': 0, 'closed': 0, 'open': 0,
        'projectCount': 0, 'domainCount': 0,
        'items': [], 'byProject': [], 'byDomain': [], 'byStatus': [], 'bySe': [],
    }
    path = _find_latest_tr3_file()
    if not path:
        _log('[WARN] 未找到 TR3 新增严重缺陷报表文件，栏目将为空')
        return result

    try:
        df = pd.read_excel(path)
    except Exception as e:
        _log(f'[ERROR] 读取 TR3 报表失败: {e}')
        return result

    df = df.fillna('')

    def _s(v):
        s = str(v).strip()
        return '' if s.lower() in ('nan', 'nat', 'none') else s

    items = []
    for _, r in df.iterrows():
        items.append({
            'seq': _s(r.get('序号', '')),
            'releaseCode': _s(r.get('发布单编码', '')),
            'releaseName': _s(r.get('发布单名称', '')),
            'creator': _s(r.get('创建人', '')),
            'createDate': _s(r.get('流程创建日期', '')),
            'se': _s(r.get('SE代表', '')),
            'issueCode': _s(r.get('问题编码', '')),
            'issueName': _s(r.get('问题名称', '')),
            'originDate': _s(r.get('原问题单创建日期', '')),
            'level': _s(r.get('问题等级', '')),
            'tr3Type': _s(r.get('TR3类型', '')),
            'domain': _s(r.get('TR3责任领域', '')) or '未标注',
            'flag': _s(r.get('TR3新增严重问题标识', '')),
            'remark': _s(r.get('TR3备注', '')),
            'status': _s(r.get('生命周期状态', '')),
        })

    # 统一字段 + 合并 2024/2025 历史清单
    for it in items:
        # 年度归属：以 TR3 发布单（流程创建日期）为准，缺失时回退问题发生时间
        y = (it.get('createDate') or it.get('originDate') or '')[:4]
        it['year'] = y if y.isdigit() else '未知'
        it['date'] = it.get('originDate') or it.get('createDate') or ''
        it['type'] = it.get('tr3Type', '')
        # 项目口径对齐历史清单：把「XXX项目TR3后新增严重问题」还原成「XXX」
        rn = (it.get('releaseName') or '').strip()
        if rn.endswith('TR3后新增严重问题'):
            it['project'] = rn.split('项目TR3后新增严重问题')[0].strip() or rn
        else:
            it['project'] = rn
        it['owner'] = ''
        it['source'] = 'plm'

    hist_items, hist_src = _load_tr3_history()
    items = items + hist_items
    items.sort(key=lambda x: (str(x.get('date') or ''), str(x.get('issueCode') or '')), reverse=True)

    def _dist(key):
        cnt = {}
        for it in items:
            k = it.get(key) or '未标注'
            cnt[k] = cnt.get(k, 0) + 1
        return [{'name': k, 'value': v} for k, v in sorted(cnt.items(), key=lambda x: -x[1])]

    closed = sum(1 for it in items if it['status'] in ('已关闭', '评审关闭'))
    unknown = sum(1 for it in items if not it['status'])
    by_year = {}
    for it in items:
        by_year[it['year']] = by_year.get(it['year'], 0) + 1
    result.update({
        'source': os.path.basename(path),
        'updateTime': datetime.fromtimestamp(os.path.getmtime(path)).strftime('%Y-%m-%d %H:%M'),
        'historySource': hist_src,
        'total': len(items),
        'closed': closed,
        'open': len(items) - closed - unknown,
        'unknown': unknown,
        'projectCount': len({it['project'] for it in items if it['project']}),
        'domainCount': len({it['domain'] for it in items}),
        'years': [{'year': k, 'count': v} for k, v in sorted(by_year.items())],
        'items': items,
        'byProject': _dist('project'),
        'byDomain': _dist('domain'),
        'byStatus': _dist('status'),
        'bySe': _dist('se'),
    })
    _log(f'[INFO] TR3新增严重缺陷: 合计 {len(items)} 条（当年 {len(items) - len(hist_items)} + 历史 {len(hist_items)}）, 来源 {os.path.basename(path)}')
    return result


# ==================== HTML 生成 ====================
def generate_html(overview, group_stats, all_details, skill_a_details, models, trend_data, round_data, tr_data, person_trend, latest_filename, tr3_data=None):
    # 获取动态分组数据
    _, GROUPS_dyn, _, GROUP_COLORS_dyn = _personnel_data()
    # 所属项目列表（按出现频次降序，未指定排最后）
    from collections import Counter as _Counter
    _proj_counter = _Counter()
    _proj_models = {}
    for d in all_details:
        p = d.get('project') or '未指定'
        m = d.get('model') or ''
        _proj_counter[p] += 1
        if p not in _proj_models:
            _proj_models[p] = []
        if m and m not in _proj_models[p]:
            _proj_models[p].append(m)
    projects = [p for p, _ in _proj_counter.most_common() if p != '未指定']
    if '未指定' in _proj_counter:
        projects.append('未指定')
    # 序列化所有 JSON
    js_data = {
        'MODELS': models,
        'PROJECTS': projects,
        'PROJECT_MODELS': _proj_models,
        'OVERVIEW': overview,
        'GROUP_STATS': group_stats,
        'ALL_DETAILS': all_details,
        'SKILL_A_DETAILS': skill_a_details,
        'TREND': trend_data,
        'PHASES': round_data,
        'TR_DATA': tr_data,
        'PERSON_TREND': person_trend,
        'TR3': tr3_data or {},
        'GROUP_NAMES': ['全部组别'] + [g['group'] for g in group_stats],
        'GROUP_COLORS': GROUP_COLORS_dyn,
        'GROUPS': [{'name': g[0], 'members': g[1]} for g in GROUPS_dyn],
    }
    json_str = json.dumps(js_data, ensure_ascii=False)

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACQAAAAjCAYAAAD8BaggAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAJcEhZcwAAFiUAABYlAUlSJPAAAAK+SURBVFhH7ZZdSJNRGMfNrOyDiC667qLbroSg24JuIwi6qZtqTjEqiGoFFRlRJF5EGYEXaRhRKYU6V6SlJm3YCGe5uTZdqWkxv6fse//OM8/me+a7V6KzKbQ//G/e95zn+XG+nicPq0w5oOX0fwJ5vPP4MjKLaCzGv6RXVoBa7V5sLjVCX2tDIBzlX9WVMSBajco3AzAPTKLN4cXak03IO96IHWdeo7zRiRl/mI8UlREg2pm7bwexTteM9v5xAShhXY2NjxYlHYhgrr3qx4biZk2gsrpePkOUVCDapltGFwp48hUFIpiLL+xC0hUDom0y1NtRqG8WktJKvc82EMFcedkvJCOvOdGEg/e6MctuU9aACIZuS2oy8rHqz4hE2QAm6UAU11DvQNe3CQaxkIR0qcGOAt1SmOLaHkzNh/goyUChSBRHHlqTgXQ1PXCO+XD+eZ+QIOHDDz4hEBJfY6lAByot7DyISTeVGJNXW2kqDf5QhM9clDSgo+wcKINomc6ML7AUhiQNyP17DttPm5CfskKp3lpmgtUzFd9eNUkDsg3PIMiqc0vvL+y+2i4ETDUl3HvzAxqso3z2oqQBbWRnpeSxDYOsnwlFYrhjcmGXoU0InOp89v7srzDD+n2aR5EIlLjS1MvQexNmUL5AGI+6hlSvu9LrWXHdc6MT476gfCAyvbw7L7TidosL9BI5Rn04+/RrPLEykdLSa1lqEDJBKPVz0o99FR9VwdIBFeqNqDC5eQRRmkD0CCoTXG5wqLagdLssrDMsKu8UxqsB0apXd/yIr7KaNIGoStiGZnDofjfOPetDmNemdKL/deYRFF3vUAXaUtrC2lq3ZrOvCfQvqmrzYNspEzqcC0C0pVXvPPxvemUMiDQ2HcDEXDC+Sk8sw8nqr6WMAiVEIMouQUtZAfob5YCWUw5oOa0yIOAPN4WzUO65mFUAAAAASUVORK5CYII=">
<title>PLM缺陷看板</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2.2.0/dist/chartjs-plugin-datalabels.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js"></script>
<script>
// 取消 datalabels 全局注册，仅在轮次图需要时启用
if (typeof ChartDataLabels !== 'undefined') Chart.unregister(ChartDataLabels);
const PLM_EXPORT_URL = 'https://plm.xgd.com/jmreport/view/1089684809031438336?pageSize=100&claims=QmVhcmVyOmV5SmhiR2NpT2lKSVV6VXhNaUo5LmV5SnpkV0lpT2lKdWFYbDFhbWxoSWl3aVkzSmxZWFJsWkNJNk1UYzNPVE15TmpVeE5qQTFOQ3dpWlhod0lqb3hOemM1TXpZNU56RTJmUS4tMU16UDJya1lYTDhUeW02Y3JzWVFMejBydzlIVHp4Z0lLWHRUMkxZOXItckk5WHpxYlVtYnNIb0RQZ2FWNk5IekZ3dGxkRTBWV1VZRWJhclg2WURUZw==';
</script>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif; background:#f0f2f5; color:#333; min-height:100vh; }}
.header {{ background:linear-gradient(135deg,#1a237e 0%,#283593 100%); color:white; padding:14px 24px; display:flex; align-items:center; gap:16px; flex-wrap:wrap; box-shadow:0 2px 8px rgba(0,0,0,.15); position:sticky; top:0; z-index:100; }}
.header h1 {{ font-size:18px; white-space:nowrap; display:flex; align-items:center; gap:8px; }}
.model-area {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
.model-label {{ font-size:13px; opacity:.8; }}
.model-dropdown {{ position:relative; display:inline-block; }}
.model-dropdown-btn {{ padding:5px 14px; border:none; border-radius:6px; font-size:13px; background:rgba(255,255,255,.15); color:white; cursor:pointer; outline:none; display:flex; align-items:center; gap:6px; }}
.model-dropdown-btn:hover {{ background:rgba(255,255,255,.25); }}
.model-menu {{ display:none; position:absolute; top:100%; left:0; margin-top:4px; background:white; border-radius:8px; box-shadow:0 4px 20px rgba(0,0,0,.25); padding:8px; z-index:200; min-width:240px; max-height:380px; overflow-y:auto; }}
.model-menu.show {{ display:block; }}
.model-menu label {{ display:flex; align-items:center; gap:8px; padding:6px 10px; cursor:pointer; font-size:13px; border-radius:4px; color:#333; }}
.model-menu label:hover {{ background:#e8eaf6; }}
.model-menu input[type=checkbox] {{ width:14px; height:14px; accent-color:#1a237e; }}
.model-tags {{ display:flex; gap:4px; flex-wrap:wrap; }}
.model-tag {{ display:inline-flex; align-items:center; gap:3px; padding:2px 10px; border-radius:12px; font-size:12px; background:rgba(255,255,255,.2); color:white; cursor:pointer; }}
.model-tag:hover {{ background:rgba(255,255,255,.35); }}
.model-actions {{ display:flex; gap:6px; margin-top:6px; padding-top:6px; border-top:1px solid #eee; }}
.model-actions button {{ flex:1; padding:4px; border:1px solid #ddd; border-radius:4px; background:white; font-size:12px; cursor:pointer; }}
.model-actions button:hover {{ background:#f5f5f5; }}
.project-menu {{ display:none; position:absolute; top:100%; left:0; margin-top:4px; background:white; border-radius:8px; box-shadow:0 4px 20px rgba(0,0,0,.25); padding:8px; z-index:200; min-width:280px; max-width:340px; max-height:420px; overflow-y:auto; }}
.project-menu.show {{ display:block; }}
.project-menu label {{ display:flex; align-items:center; gap:8px; padding:6px 10px; cursor:pointer; font-size:13px; border-radius:4px; color:#333; }}
.project-menu label:hover {{ background:#e8f5e9; }}
.project-menu input[type=checkbox] {{ width:14px; height:14px; accent-color:#2e7d32; }}
.project-tag {{ display:inline-flex; align-items:center; gap:3px; padding:2px 10px; border-radius:12px; font-size:12px; background:rgba(46,125,50,.22); color:white; cursor:pointer; }}
.project-tag:hover {{ background:rgba(46,125,50,.4); }}
.project-tag.kw {{ display:inline-flex; align-items:center; gap:3px; padding:2px 10px; border-radius:12px; font-size:12px; background:rgba(46,125,50,.4); color:white; cursor:pointer; }}
.header-time {{ margin-left:auto; font-size:11px; opacity:.6; }}
.header-right {{ display:flex; align-items:center; gap:12px; margin-left:auto; }}
.header-modelfilter {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }}
.header-modelfilter .sep {{ width:1px; height:22px; background:rgba(255,255,255,.25); margin:0 2px; }}
.file-info {{ font-size:12px; color:rgba(255,255,255,0.7); background:rgba(0,0,0,0.2); padding:4px 10px; border-radius:4px; white-space:nowrap; border:1px solid rgba(255,255,255,0.1); }}
.refresh-btn {{ padding:6px 14px; border:none; border-radius:6px; font-size:12px; background:rgba(255,255,255,.2); color:white; cursor:pointer; white-space:nowrap; }}
.refresh-btn:hover {{ background:rgba(255,255,255,.35); }}
.refresh-btn:disabled {{ opacity:.4; cursor:not-allowed; }}
.progress-wrap {{ width:80px; height:6px; background:rgba(255,255,255,.2); border-radius:3px; overflow:hidden; transition:width .3s; }}
.progress-bar {{ height:100%; width:0%; background:linear-gradient(90deg,#4caf50,#8bc34a); border-radius:3px; transition:width .3s; }}
.progress-text {{ font-size:11px; color:rgba(255,255,255,0.9); white-space:nowrap; }}

.group-dropdown {{ position:relative; display:inline-block; }}
.group-dropdown-btn {{ padding:4px 10px; border:1px solid #ccc; border-radius:4px; background:white; font-size:13px; cursor:pointer; white-space:nowrap; min-width:140px; text-align:left; color:#333; }}
.group-dropdown-btn:hover {{ border-color:#1a237e; }}
.group-dropdown-btn::after {{ content:'▼'; float:right; font-size:10px; margin-left:8px; color:#999; }}
.group-menu {{ display:none; position:absolute; top:100%; left:0; margin-top:2px; background:white; border:1px solid #ddd; border-radius:6px; box-shadow:0 4px 16px rgba(0,0,0,.15); z-index:200; min-width:200px; max-height:320px; overflow-y:auto; }}
.group-menu.show {{ display:block; }}
.group-menu label {{ display:flex; align-items:center; gap:6px; padding:4px 10px; cursor:pointer; font-size:12px; white-space:nowrap; color:#333; }}
.group-menu label:hover {{ background:#e8eaf6; }}
.group-menu input[type=checkbox] {{ width:13px; height:13px; accent-color:#1a237e; margin:0; }}
.group-menu .grp-actions {{ display:flex; gap:4px; padding:6px 8px; border-top:1px solid #eee; position:sticky; bottom:0; background:white; }}
.group-menu .grp-actions button {{ flex:1; padding:3px; border:1px solid #ddd; border-radius:3px; background:white; font-size:11px; cursor:pointer; }}
.group-menu .grp-actions button:hover {{ background:#f0f0f0; }}

.tabs {{ display:flex; background:white; border-bottom:1px solid #e0e0e0; padding:0 24px; position:sticky; top:56px; z-index:50; }}
.tab-btn {{ padding:12px 22px; cursor:pointer; border:none; background:none; font-size:14px; color:#666; border-bottom:3px solid transparent; transition:all .2s; white-space:nowrap; font-weight:500; }}
.tab-btn:hover {{ color:#1a237e; background:#f5f5ff; }}
.tab-btn.active {{ color:#1a237e; border-bottom-color:#1a237e; font-weight:600; }}
.content {{ padding:20px 24px; }}
.tab-panel {{ display:none; }}
.tab-panel.active {{ display:block; }}

.kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:14px; margin-bottom:20px; }}
.kpi-card {{ background:white; border-radius:12px; padding:18px 16px; box-shadow:0 2px 8px rgba(0,0,0,.07); text-align:center; transition:transform .2s,box-shadow .2s; }}
.kpi-card:hover {{ transform:translateY(-2px); box-shadow:0 4px 16px rgba(0,0,0,.12); }}
.kpi-val {{ font-size:30px; font-weight:700; margin:6px 0 2px; }}
.kpi-lbl {{ font-size:12px; color:#888; }}
.kpi-sub {{ font-size:11px; color:#bbb; margin-top:2px; }}
.kpi-meta {{ display:flex; align-items:center; justify-content:flex-end; gap:10px; position:relative; height:26px; margin:-21px 0 8px; }}
.kpi-meta-tip {{ font-size:11.5px; color:#9099ad; letter-spacing:.2px; }}
.kpi-meta-btn {{ font-size:12.5px; font-weight:600; color:#fff; background:linear-gradient(135deg,#1a237e 0%,#3f51b5 100%); border:none; border-radius:14px; padding:0 15px 0 12px; line-height:24px; cursor:pointer; user-select:none; box-shadow:0 3px 10px rgba(26,35,126,.32); transition:transform .15s, box-shadow .15s; }}
.kpi-meta-btn:hover {{ transform:translateY(-1px); box-shadow:0 6px 16px rgba(26,35,126,.45); }}
.kpi-meta-btn .caret {{ display:inline-block; font-size:9px; opacity:.9; margin-left:5px; transition:transform .2s; }}
.kpi-meta-btn.open .caret {{ transform:rotate(180deg); }}
@keyframes kpiBreath {{ 0%,100% {{ box-shadow:0 3px 10px rgba(26,35,126,.32); }} 50% {{ box-shadow:0 3px 20px rgba(63,81,181,.72); }} }}
.kpi-meta-btn.breath {{ animation:kpiBreath 1.9s ease-in-out 3; }}
.kpi-note {{ display:none; position:absolute; right:0; top:18px; width:min(580px,90vw); background:#fff; border:1px solid #e6e6e6; border-radius:10px; box-shadow:0 8px 26px rgba(0,0,0,.13); padding:14px 18px; font-size:12px; line-height:1.8; color:#555; z-index:160; text-align:left; }}
.kpi-note.show {{ display:block; }}
.kpi-note h4 {{ font-size:13px; color:#1a237e; font-weight:600; margin-bottom:8px; }}
.kpi-note ul {{ margin:2px 0 6px 18px; padding:0; }}
.kpi-note li {{ margin-bottom:1px; }}
.kpi-note .divider {{ height:1px; background:#eee; margin:9px 0; }}
.kpi-note b {{ color:#333; }}
.kpi-total .kpi-val {{ color:#1a237e; }}
.kpi-unfixed .kpi-val {{ color:#e53935; }}
.kpi-fixed .kpi-val {{ color:#43a047; }}
.kpi-b .kpi-val {{ color:#e65100; }}

.stats-row {{ display:flex; gap:20px; min-height:460px; }}
.overview-row {{ display:flex; gap:20px; }}
.overview-row .trend-section {{ margin-top:0; }}
.chart-col {{ flex:0.55; background:white; border-radius:12px; padding:16px; box-shadow:0 2px 8px rgba(0,0,0,.07); }}
.chart-col h3 {{ font-size:14px; margin-bottom:10px; color:#333; }}
.chart-col .chart-wrap {{ position:relative; height:400px; }}
.list-col {{ flex:1; background:white; border-radius:12px; padding:16px; box-shadow:0 2px 8px rgba(0,0,0,.07); display:flex; flex-direction:column; }}
.list-col h3 {{ font-size:14px; margin-bottom:10px; color:#333; }}
.list-col .lc {{ margin-bottom:10px; display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
.list-col .lc select {{ padding:5px 10px; border:1px solid #ccc; border-radius:6px; font-size:13px; outline:none; min-width:160px; }}
.export-btn {{ padding:6px 14px; border:none; border-radius:6px; font-size:13px; background:#1a237e; color:white; cursor:pointer; white-space:nowrap; }}
.export-btn:hover {{ background:#283593; }}
.export-btn:disabled {{ opacity:.5; cursor:not-allowed; }}
.auto-refresh-tip {{ display:none; position:sticky; top:0; z-index:300; background:#fff8e1; color:#8d6e00; padding:8px 24px; font-size:13px; text-align:center; border-bottom:1px solid #ffe082; }}
.auto-refresh-tip.show {{ display:block; }}
.refresh-modal-mask {{ display:none; position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:400; align-items:center; justify-content:center; }}
.refresh-modal-mask.show {{ display:flex; }}
.refresh-modal {{ background:white; border-radius:12px; padding:24px 28px; max-width:420px; width:90%; box-shadow:0 8px 30px rgba(0,0,0,.25); text-align:center; }}
.refresh-modal h3 {{ font-size:16px; margin-bottom:10px; color:#1a237e; }}
.refresh-modal p {{ font-size:13px; color:#666; margin-bottom:18px; line-height:1.7; }}
.refresh-modal .rm-actions {{ display:flex; gap:10px; justify-content:center; flex-wrap:wrap; }}
.refresh-modal .rm-btn {{ display:inline-block; padding:8px 18px; border:none; border-radius:6px; font-size:13px; cursor:pointer; text-decoration:none; box-sizing:border-box; }}
.rm-btn-primary {{ background:#1a237e; color:white; }}
.rm-btn-primary:hover {{ background:#283593; }}
.rm-btn-ghost {{ background:#f0f0f0; color:#555; }}
.rm-btn-ghost:hover {{ background:#e0e0e0; }}
.png-btn {{ position:absolute; top:6px; right:6px; z-index:10; padding:3px 8px; border:1px solid #ccc; border-radius:4px; background:rgba(255,255,255,.92); color:#555; font-size:11px; cursor:pointer; opacity:.75; }}
.png-btn:hover {{ opacity:1; background:#1a237e; color:white; border-color:#1a237e; }}
.png-btn-static {{ padding:4px 10px; border:1px solid #ccc; border-radius:4px; background:white; color:#555; font-size:12px; cursor:pointer; white-space:nowrap; }}
.png-btn-static:hover {{ background:#1a237e; color:white; border-color:#1a237e; }}
.list-col .lc .cnt {{ font-size:12px; color:#888; }}
.list-scroll {{ flex:1; overflow-y:auto; max-height:380px; }}
.list-col table {{ width:100%; border-collapse:collapse; font-size:12px; }}
.list-col th {{ background:#f5f5f5; padding:7px 5px; text-align:left; position:sticky; top:0; font-weight:600; color:#555; }}
.list-col td {{ padding:5px; border-bottom:1px solid #f0f0f0; }}
.list-col tr:hover {{ background:#fafaff; }}
.tag {{ display:inline-block; padding:1px 7px; border-radius:10px; font-size:10px; font-weight:500; }}
.tag-sA {{ background:#ffebee; color:#c62828; }}
.tag-sB {{ background:#fff3e0; color:#e65100; }}
.tag-sC {{ background:#e3f2fd; color:#1565c0; }}
.tag-sD {{ background:#e8f5e9; color:#2e7d32; }}
.tag-st-open {{ background:#fff3e0; color:#e65100; }}
.tag-st-fixed {{ background:#e8f5e9; color:#2e7d32; }}
.tag-st-closed {{ background:#e0e0e0; color:#555; }}

.trend-section {{ background:white; border-radius:12px; padding:20px; box-shadow:0 2px 8px rgba(0,0,0,.07); }}
.trend-section h3 {{ font-size:14px; margin-bottom:14px; color:#333; }}
.chart-container {{ position:relative; height:380px; }}

.trend-table {{ width:100%; margin-top:16px; border-collapse:collapse; font-size:12px; }}
.trend-table th {{ background:#f5f5f5; padding:6px 8px; text-align:center; position:sticky; top:0; font-weight:600; color:#555; }}
.trend-table td {{ padding:5px 8px; text-align:center; border-bottom:1px solid #f0f0f0; }}
.tr3-table th {{ text-align:left; }}
.tr3-table td {{ text-align:left; white-space:normal; vertical-align:top; }}
.tr3-table td.ellip {{ max-width:300px; }}

@media (max-width:900px) {{ .overview-row {{ flex-direction:column; }} .stats-row {{ flex-direction:column; }} .kpi-grid {{ grid-template-columns:repeat(3,1fr); }} .header {{ flex-direction:column; align-items:flex-start; }} .header-time {{ margin-left:0; }} }}
@media (max-width:600px) {{ .kpi-grid {{ grid-template-columns:repeat(2,1fr); }} .tab-btn {{ padding:10px 12px; font-size:13px; }} }}
</style>
</head>
<body>

<div class="auto-refresh-tip" id="autoRefreshTip"></div>

<div class="header">
  <h1>📊 PLM缺陷看板</h1>
  <div class="header-modelfilter">
    <div class="model-area">
      <span class="model-label">机型：</span>
      <div class="model-dropdown" id="modelDropdown">
        <button class="model-dropdown-btn" id="modelDropdownBtn" onclick="toggleModelMenu()">▼ 全部机型</button>
        <div class="model-menu" id="modelMenu"></div>
      </div>
      <div class="model-tags" id="modelTags"></div>
    </div>
    <div class="sep"></div>
    <div class="model-area">
      <span class="model-label">所属项目：</span>
      <div class="model-dropdown" id="projectDropdown">
        <button class="model-dropdown-btn" id="projectDropdownBtn" onclick="toggleProjectMenu()">▼ 选择项目</button>
        <div class="project-menu" id="projectMenu"></div>
      </div>
      <div class="model-tags" id="projectTags"></div>
    </div>
  </div>
  <div class="header-right">
    <div class="file-info">📁 数据源：{latest_filename}</div>
    <div class="progress-wrap" id="progressWrap"><div class="progress-bar" id="progressBar"></div></div>
    <span class="progress-text" id="progressText" style="display:none;font-size:11px;color:rgba(255,255,255,0.9);white-space:nowrap;"></span>
    <button class="refresh-btn" id="refreshBtn" onclick="handleRefresh()">🔄 刷新数据</button>
    <div class="header-time" id="headerTime"></div>
  </div>
</div>

<div class="tabs">
  <button class="tab-btn active" data-tab="overview">📋 缺陷总览</button>
  <button class="tab-btn" data-tab="groups">👥 各组缺陷统计</button>
  <button class="tab-btn" data-tab="persons">👤 负责人走势</button>
  <button class="tab-btn" data-tab="tr3">🚨 TR3新增严重缺陷</button>
</div>

<div class="content">
  <div id="panel-overview" class="tab-panel active">
    <div class="kpi-grid" id="kpiGrid"></div>
    <div id="kpiPhaseHint" style="display:none;margin:10px 0 -2px;padding:7px 12px;background:#eef2fb;border:1px solid #d6dff5;border-radius:6px;font-size:12.5px;color:#3a4a63;"></div>
    <div class="kpi-meta">
      <span class="kpi-meta-tip">各种指标怎么算？</span>
      <span class="kpi-meta-btn breath" onclick="toggleKpiNote(event)" title="点击查看缺陷统计计算规则">ⓘ 统计口径<span class="caret">▾</span></span>
      <div class="kpi-note" id="kpiNote">
        <h4>缺陷统计口径说明</h4>
        <div><b>数据范围</b>：全部机型，随页眉「机型 / 所属项目」筛选联动</div>
        <div><b>剔除状态</b>：测试审核不通过关闭、已取消</div>
        <div class="divider"></div>
        <ul>
          <li><b>缺陷总数</b> = 剔除后的全部记录</li>
          <li><b>未修复缺陷</b> = 总数 − 已关闭 − 评审关闭 − 已解决 − 已修复待验证</li>
          <li><b>修复率</b> = (已关闭 + 评审关闭 + 已解决 + 已修复待验证) ÷ 总数</li>
          <li><b>关闭率</b> = (已关闭 + 评审关闭 + 已解决) ÷ 总数</li>
        </ul>
        <div class="divider"></div>
        <div><b>其他栏目口径</b></div>
        <ul>
          <li><b>各组缺陷统计</b>：剔除「测试审核不通过关闭 / 已取消 / 已关闭 / 评审关闭 / 已解决」，默认展示未修复 + 已修复待验证</li>
          <li><b>负责人走势</b>：剔除「测试审核不通过关闭 / 已修复待验证 / 已关闭 / 评审关闭」，按责任人统计近 5 个自然日的未修复数量</li>
          <li><b>TR3 新增严重缺陷</b>：取自 PLM「产品问题(TR3复审)」报表，独立于页眉筛选</li>
        </ul>
      </div>
    </div>
    <div class="overview-row">
      <div class="trend-section" style="flex:1; margin-top:20px;">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <h3 style="margin:0;">🎯 TR节点缺陷数量及关闭率 <small style="color:#999;font-weight:400;">（累计关闭率 vs 目标值）</small></h3>
          <div class="group-dropdown" id="phaseDropdownTr" style="margin-left:auto;">
            <button class="group-dropdown-btn" id="phaseDropdownTrBtn" onclick="togglePhaseMenu('tr')" title="按缺陷报表「计划解决阶段」多选筛选，联动整站数据">计划解决阶段：全部</button>
            <div class="group-menu" id="phaseMenuTr"></div>
          </div>
        </div>
        <div id="trPhaseHint" style="display:none;margin:8px 0 0;font-size:12px;color:#5a6b7d;"></div>
        <div class="chart-container" style="height:350px;"><canvas id="trChart"></canvas></div>
        <table class="trend-table" style="margin-top:14px;"><thead><tr><th>TR节点</th><th>包含阶段</th><th>缺陷总数</th><th>已关闭+评审关闭</th><th>关闭率</th><th>目标值</th><th>状态</th><th>差距</th></tr></thead><tbody id="trTableBody"></tbody></table>
      </div>
      <div class="trend-section" style="flex:1; margin-top:20px;">
        <h3>🔁 各阶段 & 测试轮次缺陷分布 <small style="color:#999;font-weight:400;">（横轴=轮次按时序排列，底部括线=阶段分组）</small></h3>
        <div class="chart-container" style="min-height:480px;"><canvas id="roundChart"></canvas></div>
        <table class="trend-table" style="margin-top:14px;"><thead><tr><th>阶段</th><th>总数</th><th style="color:#D32F2F">严重</th><th style="color:#1976D2">一般</th><th style="color:#388E3C">优化建议</th></tr></thead><tbody id="roundTableBody"></tbody></table>
      </div>
    </div>
    <div class="trend-section" style="margin-top:20px;">
      <h3>📈 修复率 &amp; 关闭率走势 <small style="color:#999;font-weight:400;">（按机型筛选变化，近15天）</small></h3>
      <div class="chart-container" style="min-height:340px;"><canvas id="trendChart"></canvas></div>
    </div>
  </div>
  <div id="panel-groups" class="tab-panel">
    <div class="stats-row">
      <div class="chart-col"><h3>📊 各组未修复缺陷分布 <small style="color:#999;font-weight:400;">（未修复状态，按缺陷等级分层）</small><span id="groupChartTotal" style="margin-left:8px;font-size:13px;color:#e65100;font-weight:700;white-space:nowrap;"></span></h3><div class="chart-wrap"><canvas id="groupChart"></canvas></div></div>
      <div class="list-col">
        <h3>📋 缺陷明细 <small style="color:#999;font-weight:400;">（可按计划解决阶段 / 全部缺陷状态筛选）</small></h3>
        <div class="lc" style="flex-wrap:wrap; gap:6px;">
          <div class="group-dropdown" id="phaseDropdown">
            <button class="group-dropdown-btn" id="phaseDropdownBtn" onclick="togglePhaseMenu()">计划解决阶段：全部</button>
            <div class="group-menu" id="phaseMenu"></div>
          </div>
          <select id="statusScopeFilter" onchange="onScopeChange()">
            <option value="all">全部缺陷状态：全部</option>
            <option value="open">全部缺陷状态：仅未关闭</option>
            <option value="closed">全部缺陷状态：仅已关闭</option>
          </select>
          <select id="statusFilter" onchange="updateGroupSelect();updateFilterSevCounts();updateScopeSummary();renderGroupList()">
            <option value="all">未关闭缺陷状态：全部</option>
            <option value="unfixed">未关闭缺陷状态：未修复</option>
            <option value="to_verify">未关闭缺陷状态：已修复待验证</option>
          </select>
          <div class="group-dropdown" id="groupDropdown">
            <button class="group-dropdown-btn" id="groupDropdownBtn" onclick="toggleGroupMenu()">全部组别</button>
            <div class="group-menu" id="groupMenu"></div>
          </div>
          <select id="severitySelect" onchange="updateGroupSelect();updateFilterSevCounts();updateScopeSummary();renderGroupList()">
            <option value="all">缺陷等级：全部</option>
            <option value="严重">缺陷等级：严重</option>
            <option value="一般">缺陷等级：一般</option>
            <option value="优化建议">缺陷等级：优化建议</option>
          </select>
          <button class="export-btn" id="exportBtn" onclick="exportGroupDetails()">📥 导出明细</button>
          <span class="cnt" id="listCount"></span>
        </div>
        <div id="scopeSummary" style="font-size:12.5px;color:#607d8b;margin:-2px 0 8px;"></div>
        <div class="list-scroll">
          <table><thead><tr><th>编号</th><th>描述</th><th>责任人</th><th>机型</th><th>状态</th><th>缺陷等级</th><th>计划解决阶段</th></tr></thead><tbody id="listBody"></tbody></table>
        </div>
      </div>
    </div>
  </div>
  <div id="panel-persons" class="tab-panel">
    <div class="trend-section" style="margin-bottom:16px;">
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
        <h3 style="margin:0;">👤 负责人近5天未修复缺陷走势 <small style="color:#999;font-weight:400;">（剔除关闭类状态，机型随页眉筛选，支持全部机型）</small></h3>
        <div style="margin-left:auto;display:flex;align-items:center;gap:8px;">
          <label style="font-size:13px;color:#555;">组别：</label>
          <select id="personGroupSelect" onchange="renderPersonTrend()" style="padding:5px 10px;border:1px solid #ccc;border-radius:6px;font-size:13px;outline:none;min-width:180px;">
            <option value="">全部组别</option>
          </select>
        </div>
      </div>
    </div>
    <div style="display:flex; gap:20px; flex-wrap:wrap; align-items:flex-start;">
      <div class="trend-section" style="flex:1; min-width:320px;" id="personLeftCol">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <h3>📊 各责任人每日未修复缺陷数量 <small style="color:#999;font-weight:400;">（左列=责任人，横行=日期及数量）</small></h3>
          <button class="png-btn-static" onclick="downloadTablePNG()">📸 导出PNG</button>
        </div>
        <div class="list-scroll" style="max-height:560px;" id="personTableWrap">
          <table class="trend-table" id="personTrendTable"><thead></thead><tbody></tbody></table>
        </div>
        <!-- 走势图块（根据表格高度自动排到左列或右列） -->
        <div id="personLineWrap" style="display:none;">
          <h3 style="margin-top:18px;">📈 近5天走势图 <small style="color:#999;font-weight:400;">（横轴=日期，每条线=一名责任人）</small></h3>
          <div class="chart-container" style="min-height:250px;position:relative;"><canvas id="personChart"></canvas><button class="png-btn" onclick="downloadPNG('personChart','负责人走势图')">📸 导出PNG</button></div>
        </div>
      </div>
      <div class="trend-section" style="flex:1; min-width:320px;" id="personRightCol">
        <div id="personBarWrap">
          <h3>📊 组内各负责人缺陷数量 <small style="color:#999;font-weight:400;">（最新一天，按严重程度堆叠）</small></h3>
          <div class="chart-container" style="min-height:250px;position:relative;"><canvas id="personBarChart"></canvas><button class="png-btn" onclick="downloadPNG('personBarChart','负责人缺陷数量')">📸 导出PNG</button></div>
        </div>
      </div>
    </div>
  </div>
</div>


  <div id="panel-tr3" class="tab-panel">
    <div class="kpi-grid" id="tr3KpiGrid"></div>
    <div class="overview-row" style="margin-top:16px;">
      <div class="trend-section" style="flex:1; min-width:270px;">
        <h3>📅 各年度对比 <small style="color:#999;font-weight:400;">（点击柱子切换年度）</small></h3>
        <div class="chart-container" style="height:270px;position:relative;"><canvas id="tr3YearChart"></canvas><button class="png-btn" onclick="downloadPNG('tr3YearChart','TR3各年度对比')">📸 导出PNG</button></div>
      </div>
      <div class="trend-section" style="flex:1; min-width:270px;">
        <h3>📊 各项目分布 <small style="color:#999;font-weight:400;">（TOP10）</small></h3>
        <div class="chart-container" style="height:270px;position:relative;"><canvas id="tr3ProjectChart"></canvas><button class="png-btn" onclick="downloadPNG('tr3ProjectChart','TR3各项目分布')">📸 导出PNG</button></div>
      </div>
      <div class="trend-section" style="flex:1; min-width:270px;">
        <h3>🧩 责任领域分布</h3>
        <div class="chart-container" style="height:270px;position:relative;"><canvas id="tr3DomainChart"></canvas><button class="png-btn" onclick="downloadPNG('tr3DomainChart','TR3责任领域分布')">📸 导出PNG</button></div>
      </div>
    </div>
    <div class="trend-section" style="margin-top:16px;">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <h3 style="margin:0;">📋 TR3 新增严重缺陷明细 <small style="color:#999;font-weight:400;" id="tr3SourceInfo"></small></h3>
        <div id="tr3YearBar" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-left:auto;"></div>
        <button class="export-btn" onclick="exportTr3Excel()">📥 导出明细</button>
      </div>
      <div class="list-scroll" style="max-height:520px;margin-top:10px;">
        <table class="trend-table tr3-table">
          <thead><tr>
            <th>序号</th><th>年度</th><th>项目 / 发布单</th><th>问题编码</th><th>问题名称</th><th>问题等级</th>
            <th>类型</th><th>责任领域</th><th>模块负责人 / SE</th><th>问题日期</th><th>生命周期状态</th>
          </tr></thead>
          <tbody id="tr3TableBody"></tbody>
        </table>
      </div>
    </div>
  </div>

<script>
const DATA = {json_str};

let selModels = [];
let selProjects = [];  // 所属项目多选（空=全部）
let selGroups = [];  // 多选组别
let grpAllSel = true;  // 组别=全部：筛选变化后新出现的组自动纳入（避免切换阶段时把已选组别永久抹掉）
let selPhases = [];  // 多选计划解决阶段（空=全部）
let groupChart = null, trendChart = null, roundChart = null, trChart = null, personChart = null, personBarChart = null;

function modelOK(d) {{
  // 机型 AND 所属项目 双维度筛选（任一未选择=全部）
  if (selModels.length > 0 && !selModels.includes(d.model)) return false;
  if (selProjects.length > 0 && !selProjects.includes(d.project || '未指定')) return false;
  return true;
}}

// 计划解决阶段（全局多选，空=全部）：总览 KPI / TR节点 / 阶段轮次 / 走势 / 各组分布 / 明细 / 负责人走势 全部走这里
function phaseOK(d) {{
  const ph = selPhases || [];
  if (!ph.length) return true;
  return ph.indexOf(d.resolvePhase || '未填写') > -1;
}}

function phaseOKVal(v) {{
  const ph = selPhases || [];
  if (!ph.length) return true;
  return ph.indexOf(v || '未填写') > -1;
}}

function getActiveModels() {{
  // 当前生效的机型集合：机型筛选 ∩ 所属项目涉及的机型
  let models = selModels.length > 0 ? selModels : DATA.MODELS;
  if (selProjects.length > 0 && DATA.PROJECT_MODELS) {{
    const pm = new Set();
    selProjects.forEach(p => {{
      (DATA.PROJECT_MODELS[p] || []).forEach(m => {{ if (DATA.MODELS.includes(m)) pm.add(m); }});
    }});
    if (pm.size > 0) models = models.filter(m => pm.has(m));
  }}
  return models;
}}

// ===== Init =====
function init() {{
  // 默认全选所有机型；所属项目默认"未选择"="全部项目"（不占篇幅，点选某项目即单选）
  selModels = [...DATA.MODELS];
  selProjects = [];
  selGroups = [];
  checkAutoRefresh();
  initModelMenu();
  initProjectMenu();
  initGroupSelect();
  initPhaseOptions();
  updateScopeSummary();
  initPersonGroupSelect();
  renderOverview();
  renderGroupChart();
  renderGroupList();
  renderTrend();
  renderRoundChart();
  renderTrChart();
  renderPersonTrend();
  renderTr3();
  maybeAutoShowKpiNote();
  document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', function() {{
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    document.querySelectorAll('.tab-btn').forEach(x => x.classList.remove('active'));
    this.classList.add('active');
    document.getElementById('panel-' + this.dataset.tab).classList.add('active');
    if (this.dataset.tab === 'groups' && groupChart) groupChart.resize();
    if (this.dataset.tab === 'overview' && trendChart) trendChart.resize();
    if (this.dataset.tab === 'overview' && roundChart) roundChart.resize();
    if (this.dataset.tab === 'overview' && trChart) trChart.resize();
    if (this.dataset.tab === 'persons' && personChart) personChart.resize();
    if (this.dataset.tab === 'persons' && personBarChart) personBarChart.resize();
    if (this.dataset.tab === 'persons') relayoutPerson();
    if (this.dataset.tab === 'tr3' && tr3ProjectChart) {{ tr3ProjectChart.resize(); tr3DomainChart.resize(); }}
  }}));
  document.addEventListener('click', function(e) {{
    const dd = document.getElementById('modelDropdown');
    if (!dd.contains(e.target)) document.getElementById('modelMenu').classList.remove('show');
    const pd = document.getElementById('projectDropdown');
    if (pd && !pd.contains(e.target)) document.getElementById('projectMenu').classList.remove('show');
    // 统计口径浮层：点击外部关闭
    const kn = document.getElementById('kpiNote');
    if (kn && kn.classList.contains('show')) {{
      const kb = document.querySelector('.kpi-meta-btn');
      if (!kn.contains(e.target) && (!kb || !kb.contains(e.target))) {{
        kn.classList.remove('show');
        if (kb) kb.classList.remove('open');
      }}
    }}
  }});
}}

function checkAutoRefresh() {{
  // 内网服务端自动刷新状态提示 + 数据源时间显示（GitHub Pages 无后端，请求失败自动忽略）
  fetch('/api/status').then(r => r.json()).then(s => {{
    // 服务端记录过 API 实时刷新 → 数据源标签显示获取时间点（F5 后依然显示）
    if (s.last_api_finish) {{
      const d = new Date(s.last_api_finish);
      const ts = d.getFullYear() + '/' + String(d.getMonth()+1).padStart(2,'0') + '/' + String(d.getDate()).padStart(2,'0') + ' ' + String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
      const fi = document.querySelector('.file-info');
      if (fi && fi.textContent.indexOf('产品问题报表') !== -1) {{
        fi.textContent = '📡 数据来源' + ts;
      }}
    }}
    const tip = document.getElementById('autoRefreshTip');
    if (!tip) return;
    if (s.running) {{
      tip.textContent = '🔄 检测到最新报表，正在自动更新看板（' + (s.stage || '处理中') + '）…完成后请刷新页面';
      tip.classList.add('show');
    }} else if (s.result === 'ok' && s.last_finish) {{
      const finish = new Date(s.last_finish).getTime();
      if (Date.now() - finish < 5 * 60 * 1000) {{
        tip.textContent = '✅ 看板已自动更新至最新报表，请刷新页面查看';
        tip.classList.add('show');
        setTimeout(function() {{ tip.classList.remove('show'); }}, 8000);
      }}
    }}
  }}).catch(function() {{ /* 非内网环境无 /api/status，忽略 */ }});
}}

function closeRefreshModal() {{
  document.getElementById('refreshModal').classList.remove('show');
}}

function initModelMenu() {{
  const menu = document.getElementById('modelMenu');
  // 搜索框
  const searchInput = document.createElement('input');
  searchInput.type = 'text';
  searchInput.placeholder = '🔍 搜索机型...';
  searchInput.style.cssText = 'width:100%;padding:6px 8px;border:1px solid #ddd;border-radius:6px;font-size:13px;outline:none;margin-bottom:6px;box-sizing:border-box;';
  searchInput.oninput = function() {{
    const q = this.value.trim().toLowerCase();
    const items = menu.querySelectorAll('.model-item');
    let matchCount = 0;
    items.forEach(item => {{
      const name = item.dataset.name.toLowerCase();
      if(!q || name.includes(q)) {{
        item.style.display = '';
        if(q) {{ item.querySelector('input').checked = true; matchCount++; }}
      }} else {{
        item.style.display = 'none';
      }}
    }});
    if(q) {{
      // Auto-select searched models
      selModels = [];
      items.forEach(item => {{
        if(item.style.display !== 'none') {{
          selModels.push(item.dataset.name);
        }}
      }});
      const allCb = document.querySelector('#modelMenu > input[type=checkbox]');
      if(allCb) allCb.checked = selModels.length === DATA.MODELS.length;
      updateModelTags(); refreshAll();
    }}
  }};
  searchInput.onfocus = function() {{ this.select(); }};
  menu.appendChild(searchInput);
  // 全选勾选框
  const allLabel = document.createElement('label');
  allLabel.style.cssText = 'border-bottom:1px solid #eee;padding-bottom:8px;margin-bottom:4px;font-weight:600;display:flex;align-items:center;gap:8px;font-size:13px;';
  const allCb = document.createElement('input');
  allCb.type = 'checkbox'; allCb.checked = true;
  allCb.onchange = function() {{
    const checked = allCb.checked;
    menu.querySelectorAll('.model-item input[type=checkbox]').forEach(c => c.checked = checked);
    selModels = checked ? [...DATA.MODELS] : [];
    updateModelTags(); refreshAll();
  }};
  allLabel.appendChild(allCb); allLabel.appendChild(document.createTextNode(' 全选 (' + DATA.MODELS.length + ' 个机型)'));
  menu.appendChild(allLabel);
  // 各机型
  DATA.MODELS.forEach(m => {{
    const label = document.createElement('label');
    label.className = 'model-item';
    label.dataset.name = m;
    label.style.cssText = 'display:flex;align-items:center;gap:8px;padding:4px 8px;cursor:pointer;font-size:13px;border-radius:4px;color:#333;';
    label.onmouseenter = function() {{ this.style.background = '#e8eaf6'; }};
    label.onmouseleave = function() {{ this.style.background = ''; }};
    const cb = document.createElement('input');
    cb.type = 'checkbox'; cb.checked = true;
    cb.onchange = function() {{
      if (cb.checked) {{ if(!selModels.includes(m)) selModels.push(m); }}
      else {{ selModels = selModels.filter(x => x !== m); }}
      const allCb = document.querySelector('#modelMenu > input[type=checkbox]');
      if(allCb) allCb.checked = selModels.length === DATA.MODELS.length;
      updateModelTags(); refreshAll();
    }};
    label.appendChild(cb); label.appendChild(document.createTextNode(m));
    menu.appendChild(label);
  }});
  updateModelTags();
}}

function toggleModelMenu() {{ document.getElementById('modelMenu').classList.toggle('show'); }}

function initProjectMenu() {{
  const menu = document.getElementById('projectMenu');
  menu.innerHTML = '';
  // 搜索框
  const searchInput = document.createElement('input');
  searchInput.type = 'text';
  searchInput.placeholder = '🔍 搜索项目...';
  searchInput.style.cssText = 'width:100%;padding:6px 8px;border:1px solid #ddd;border-radius:6px;font-size:13px;outline:none;margin-bottom:6px;box-sizing:border-box;';
  searchInput.oninput = function() {{
    const q = this.value.trim().toLowerCase();
    menu.querySelectorAll('.project-item').forEach(item => {{
      item.style.display = (!q || item.dataset.name.toLowerCase().includes(q)) ? '' : 'none';
    }});
  }};
  searchInput.onfocus = function() {{ this.select(); }};
  menu.appendChild(searchInput);
  // 全选/清空 按钮行
  const actRow = document.createElement('div');
  actRow.style.cssText = 'display:flex;gap:6px;border-bottom:1px solid #eee;padding-bottom:8px;margin-bottom:4px;';
  const btnAll = document.createElement('button');
  btnAll.textContent = '全选';
  btnAll.style.cssText = 'flex:1;padding:4px;border:1px solid #ddd;border-radius:4px;background:#2e7d32;color:white;font-size:12px;cursor:pointer;';
  btnAll.onclick = function() {{
    selProjects = (DATA.PROJECTS || []).slice();
    menu.querySelectorAll('.project-item input[type=checkbox]').forEach(c => c.checked = true);
    updateProjectTags(); refreshAll();
  }};
  const btnNone = document.createElement('button');
  btnNone.textContent = '清空';
  btnNone.style.cssText = 'flex:1;padding:4px;border:1px solid #ddd;border-radius:4px;background:white;color:#555;font-size:12px;cursor:pointer;';
  btnNone.onclick = function() {{
    selProjects = [];
    menu.querySelectorAll('.project-item input[type=checkbox]').forEach(c => c.checked = false);
    updateProjectTags(); refreshAll();
  }};
  actRow.appendChild(btnAll); actRow.appendChild(btnNone);
  menu.appendChild(actRow);
  // 各项目
  (DATA.PROJECTS || []).forEach(p => {{
    const label = document.createElement('label');
    label.className = 'project-item';
    label.dataset.name = p;
    label.style.cssText = 'display:flex;align-items:center;gap:8px;padding:4px 8px;cursor:pointer;font-size:13px;border-radius:4px;color:#333;';
    label.onmouseenter = function() {{ this.style.background = '#e8f5e9'; }};
    label.onmouseleave = function() {{ this.style.background = ''; }};
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = selProjects.length > 0 && selProjects.includes(p);
    cb.onchange = function() {{
      const allP = DATA.PROJECTS || [];
      const isAllState = selProjects.length === 0 || selProjects.length >= allP.length;
      if (cb.checked) {{
        if (isAllState) {{
          // 从"全部"直接进入"只选该项目"
          selProjects = [p];
          menu.querySelectorAll('.project-item input[type=checkbox]').forEach(c => {{ if (c !== cb) c.checked = false; }});
        }} else {{
          if (!selProjects.includes(p)) selProjects.push(p);
        }}
      }} else {{
        selProjects = selProjects.filter(x => x !== p);
        // 取消到空 = 全部项目
      }}
      updateProjectTags(); refreshAll();
    }};
    label.appendChild(cb); label.appendChild(document.createTextNode(p));
    menu.appendChild(label);
  }});
  updateProjectTags();
}}

function toggleProjectMenu() {{ document.getElementById('projectMenu').classList.toggle('show'); }}

function updateProjectTags() {{
  const tags = document.getElementById('projectTags');
  const btn = document.getElementById('projectDropdownBtn');
  tags.innerHTML = '';
  const all = DATA.PROJECTS || [];
  // 未选择或全选 = 全部项目：不显示标签
  if (selProjects.length === 0 || selProjects.length >= all.length) {{
    btn.textContent = '▼ 全部项目 (' + all.length + ')';
    return;
  }}
  btn.textContent = '▼ 已选 ' + selProjects.length + '/' + all.length;
  selProjects.forEach(p => {{
    const t = document.createElement('span'); t.className = 'project-tag';
    t.textContent = p + ' ✕';
    t.onclick = function() {{
      selProjects = selProjects.filter(x => x !== p);
      const menu = document.getElementById('projectMenu');
      menu.querySelectorAll('.project-item').forEach(item => {{
        if (item.dataset.name === p) item.querySelector('input').checked = false;
      }});
      updateProjectTags(); refreshAll();
    }};
    tags.appendChild(t);
  }});
  if (selProjects.length > 6) {{
    const more = document.createElement('span');
    more.className = 'project-tag kw';
    more.textContent = '+' + (selProjects.length - 6) + ' ...';
    tags.appendChild(more);
  }}
}}

function updateModelTags() {{
  const tags = document.getElementById('modelTags');
  const btn = document.getElementById('modelDropdownBtn');
  tags.innerHTML = '';
  const all = DATA.MODELS || [];
  // 未选择或全选 = 全部机型：不显示标签，避免占篇幅
  if (selModels.length === 0 || selModels.length >= all.length) {{
    btn.textContent = '▼ 全部机型 (' + all.length + ')';
    return;
  }}
  btn.textContent = '▼ 已选 ' + selModels.length + '/' + all.length;
  selModels.forEach(m => {{
    const t = document.createElement('span'); t.className='model-tag';
    t.textContent = m + ' ✕';
    t.onclick = function() {{ selModels = selModels.filter(x => x !== m);
      document.querySelectorAll('#modelMenu input[type=checkbox]').forEach(c => {{ if(c.nextSibling && c.nextSibling.textContent && c.nextSibling.textContent.trim() === m) c.checked = false; }});
      const allCb = document.querySelector('#modelMenu input[type=checkbox]');
      if(allCb) allCb.checked = selModels.length === DATA.MODELS.length;
      updateModelTags(); refreshAll(); }};
    tags.appendChild(t);
  }});
}}

// ===== 组明细筛选：计划解决阶段 / 全部缺陷状态（已关闭 / 未关闭） =====
const GRP_SCOPE_CLOSED = ['已关闭', '评审关闭', '已解决'];
const GRP_SCOPE_EXCLUDE = ['测试审核不通过关闭', '已取消'];

function grpPhaseList() {{
  // 空数组 = 全部阶段
  return selPhases || [];
}}

function grpScopeValue() {{
  const el = document.getElementById('statusScopeFilter');
  return el ? el.value : 'all';
}}

// 基集：机型筛选 + 固定剔除 + 计划解决阶段筛选（多选，不含状态范围）
function grpBase() {{
  const phases = grpPhaseList();
  return DATA.ALL_DETAILS.filter(function (d) {{
    if (!modelOK(d)) return false;
    if (GRP_SCOPE_EXCLUDE.indexOf(d.status) > -1) return false;
    if (phases.length) {{
      const p = d.resolvePhase || '未填写';
      if (phases.indexOf(p) === -1) return false;
    }}
    return true;
  }});
}}

function grpApplyScope(items, scope) {{
  if (scope === 'open') {{
    return items.filter(function (d) {{ return GRP_SCOPE_CLOSED.indexOf(d.status) === -1; }});
  }}
  if (scope === 'closed') {{
    return items.filter(function (d) {{ return GRP_SCOPE_CLOSED.indexOf(d.status) > -1; }});
  }}
  return items;
}}

function grpApplyStatus(items, scope) {{
  if (scope === 'closed') return items;   // 仅已关闭时「未关闭缺陷状态」不生效
  const st = document.getElementById('statusFilter');
  const v = st ? st.value : 'all';
  if (v === 'unfixed') return items.filter(function (d) {{ return d.status !== '已修复待验证'; }});
  if (v === 'to_verify') return items.filter(function (d) {{ return d.status === '已修复待验证'; }});
  return items;
}}

function onScopeChange() {{
  const scope = grpScopeValue();
  const st = document.getElementById('statusFilter');
  if (st) {{
    const closedOnly = scope === 'closed';
    st.disabled = closedOnly;
    st.style.opacity = closedOnly ? '.45' : '1';
    if (closedOnly) st.value = 'all';
  }}
  updateGroupSelect();
  updateFilterSevCounts();
  updateScopeSummary();
  renderGroupList();
}}

function updateScopeSummary() {{
  const el = document.getElementById('scopeSummary');
  if (!el) return;
  const base = grpBase();
  const closed = base.filter(function (d) {{ return GRP_SCOPE_CLOSED.indexOf(d.status) > -1; }}).length;
  const open = base.length - closed;
  const scope = grpScopeValue();
  let note = '';
  if (scope === 'closed') note = '（当前只看已关闭）';
  else if (scope === 'open') note = '（当前只看未关闭）';
  el.innerHTML = '计划解决阶段累计 <b>' + base.length + '</b> 条：已关闭 <b style="color:#2e7d32">' + closed +
    '</b> · 未关闭 <b style="color:#e65100">' + open + '</b> ' + note;
}}

// 计划解决阶段：多选下拉（两个入口共享同一状态：Tab2 明细筛选 + Tab1 TR节点卡片）
function _phaseCounts() {{
  const cnt = {{}};
  DATA.ALL_DETAILS.forEach(function (d) {{
    if (!modelOK(d)) return;
    if (GRP_SCOPE_EXCLUDE.indexOf(d.status) > -1) return;
    const p = d.resolvePhase || '未填写';
    cnt[p] = (cnt[p] || 0) + 1;
  }});
  return cnt;
}}

function initPhaseOptions() {{
  const cnt = _phaseCounts();
  const keys = Object.keys(cnt).sort(function (a, b) {{ return cnt[b] - cnt[a]; }});
  // 保留仍然有效的已选项
  const valid = new Set(keys);
  selPhases = (selPhases || []).filter(function (k) {{ return valid.has(k); }});

  let html = '';
  keys.forEach(function (k) {{
    const checked = selPhases.length === 0 || selPhases.indexOf(k) > -1 ? 'checked' : '';
    html += '<label><input type="checkbox" value="' + escAttr(k) + '" ' + checked +
      ' onchange="onPhaseCheckbox(event)">' + escHtmlJs(k) + ' <span style="color:#999;font-size:11px;">(' + cnt[k] + ')</span></label>';
  }});
  if (!keys.length) html = '<div style="padding:8px 10px;font-size:12px;color:#999;">无可选项</div>';
  html += '<div class="grp-actions">' +
    '<button type="button" onclick="selectAllPhases()">全选</button>' +
    '<button type="button" onclick="deselectAllPhases()">清空（=全部）</button></div>';
  ['phaseMenu', 'phaseMenuTr'].forEach(function (id) {{
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  }});
  updatePhaseDropdownLabel();
  updateTrPhaseHint();
}}

function escAttr(s) {{
  return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}}
function escHtmlJs(s) {{
  return escAttr(s);
}}

function onPhaseCheckbox(ev) {{
  let scope = document.getElementById('phaseMenu');
  if (ev && ev.target && ev.target.closest) {{
    const m = ev.target.closest('.group-menu');
    if (m) scope = m;
  }}
  if (!scope) return;
  const boxes = Array.from(scope.querySelectorAll('input'));
  selPhases = boxes.filter(function (c) {{ return c.checked; }}).map(function (c) {{ return c.value; }});
  if (selPhases.length >= boxes.length) selPhases = [];   // 全选 = 不筛选
  initPhaseOptions();   // 同步两个下拉的勾选状态
  onPhaseChange();
}}

function togglePhaseMenu(which) {{
  const id = which === 'tr' ? 'phaseMenuTr' : 'phaseMenu';
  const otherId = which === 'tr' ? 'phaseMenu' : 'phaseMenuTr';
  const menu = document.getElementById(id);
  const other = document.getElementById(otherId);
  if (other) other.classList.remove('show');
  if (menu) menu.classList.toggle('show');
}}

function selectAllPhases() {{
  selPhases = [];
  initPhaseOptions();
  onPhaseChange();
}}

function deselectAllPhases() {{
  selPhases = [];
  initPhaseOptions();
  onPhaseChange();
}}

function clearPhases() {{
  selPhases = [];
  initPhaseOptions();
  onPhaseChange();
}}

function updatePhaseDropdownLabel() {{
  const total = document.querySelectorAll('#phaseMenu input').length;
  let txt, on;
  if (!selPhases.length) {{
    txt = '计划解决阶段：全部'; on = false;
  }} else if (selPhases.length <= 2) {{
    txt = '计划解决阶段：' + selPhases.join('、'); on = true;
  }} else {{
    txt = '计划解决阶段：已选 ' + selPhases.length + '/' + total + ' 项'; on = true;
  }}
  ['phaseDropdownBtn', 'phaseDropdownTrBtn'].forEach(function (id) {{
    const btn = document.getElementById(id);
    if (!btn) return;
    btn.textContent = txt;
    btn.style.borderColor = on ? '#1a237e' : '';
    btn.style.background = on ? '#e8eaf6' : '';
  }});
}}

function updateTrPhaseHint() {{
  const el = document.getElementById('trPhaseHint');
  if (!el) return;
  if ((selPhases || []).length) {{
    el.innerHTML = '🎯 已按计划解决阶段筛选：<b>' + selPhases.join('、') + '</b>（全站联动）' +
      ' <span style="color:#1a237e;text-decoration:underline;cursor:pointer;" onclick="clearPhases()">清除筛选</span>';
    el.style.display = 'block';
  }} else {{
    el.style.display = 'none';
  }}
}}

function onPhaseChange() {{
  updateGroupSelect();
  updateFilterSevCounts();
  updateScopeSummary();
  renderGroupList();
  renderOverview();      // 缺陷总览 KPI
  renderTrChart();       // TR节点缺陷数量及关闭率
  renderRoundChart();    // 各阶段 & 测试轮次分布
  renderTrend();         // 修复率/关闭率走势
  renderGroupChart();    // 各组未修复缺陷分布
  renderPersonTrend();   // 负责人走势
}}

function initGroupSelect() {{
  updateGroupSelect();
}}

function updateGroupSelect() {{
  // 缺陷明细基集：受「计划解决阶段 + 全部缺陷状态 + 未关闭缺陷状态」三重筛选
  const scope = grpScopeValue();
  const sevFilter = document.getElementById('severitySelect').value;
  let items = grpApplyStatus(grpApplyScope(grpBase(), scope), scope);
  // 应用严重程度筛选
  if (sevFilter === '严重') items = items.filter(d => (d.severity||'').includes('致命')||(d.severity||'').includes('严重'));
  else if (sevFilter === '一般') items = items.filter(d => !(d.severity||'').includes('致命')&&!(d.severity||'').includes('严重')&&!(d.severity||'').includes('建议'));
  else if (sevFilter === '优化建议') items = items.filter(d => (d.severity||'').includes('建议'));
  // 按当前筛选统计各组数量
  const groupCounts = {{}};
  items.forEach(d => {{ groupCounts[d.group] = (groupCounts[d.group]||0)+1; }});
  // 统计"其他"（组别不在人员分组表中的缺陷）
  const knownGroups = new Set(DATA.GROUPS.map(g => g.name));
  let otherCount = 0;
  Object.entries(groupCounts).forEach(([g, c]) => {{ if (!knownGroups.has(g)) otherCount += c; }});
  // 构建下拉菜单：是否显示由「机型+阶段」基集决定，括号里的数字按当前筛选统计
  //（避免切到"仅已关闭"时把没有关闭项的组从菜单里抹掉，导致已选组别被永久移除）
  const universe = grpBase();
  const universeSet = new Set(universe.map(d => d.group));
  const menu = document.getElementById('groupMenu');
  let html = '';
  DATA.GROUPS.forEach(g => {{
    if (!universeSet.has(g.name)) return;   // 该机型/阶段下没有这个组
    const cnt = groupCounts[g.name] || 0;
    const checked = selGroups.length === 0 || selGroups.includes(g.name) ? 'checked' : '';
    html += `<label><input type="checkbox" value="${{g.name}}" ${{checked}} onchange="onGroupCheckbox()">${{g.name}} <span style="color:#999;font-size:11px;">(${{cnt}})</span></label>`;
  }});
  // 添加"其他"组（兜底组）
  if (universe.some(d => !knownGroups.has(d.group))) {{
    const otherChecked = selGroups.length === 0 || selGroups.includes('其他') ? 'checked' : '';
    html += `<label style="border-top:1px dashed #ddd;margin-top:4px;padding-top:6px;"><input type="checkbox" value="其他" ${{otherChecked}} onchange="onGroupCheckbox()">其他 <span style="color:#e65100;font-size:11px;">(${{otherCount}}) 未匹配到组别的人员</span></label>`;
  }}
  html += '<div class="grp-actions"><button onclick="selectAllGroups()">全选</button><button onclick="deselectAllGroups()">清空</button></div>';
  menu.innerHTML = html;
  // 已选组别收敛：原先"全部"→自动全选当前可见组（新出现的组也纳入）；否则只保留仍存在的组
  const validValues = new Set(Array.from(menu.querySelectorAll('input')).map(c => c.value));
  if (grpAllSel) {{
    menu.querySelectorAll('input').forEach(c => {{ c.checked = true; }});
    selGroups = Array.from(validValues);
  }} else {{
    if (validValues.size > 0 && selGroups.length === 0) selGroups = [];
    selGroups = selGroups.filter(g => validValues.has(g));
  }}
  updateGroupDropdownLabel();
}}

function onGroupCheckbox() {{
  selGroups = Array.from(document.querySelectorAll('#groupMenu input:checked')).map(c => c.value);
  grpAllSel = selGroups.length >= document.querySelectorAll('#groupMenu input').length;
  updateGroupDropdownLabel();
  updateFilterSevCounts();
  renderGroupList();
}}

function toggleGroupMenu() {{
  const menu = document.getElementById('groupMenu');
  menu.classList.toggle('show');
}}

function selectAllGroups() {{
  grpAllSel = true;
  document.querySelectorAll('#groupMenu input').forEach(c => c.checked = true);
  selGroups = Array.from(document.querySelectorAll('#groupMenu input')).map(c => c.value);
  updateGroupDropdownLabel();
  updateFilterSevCounts();
  renderGroupList();
}}

function deselectAllGroups() {{
  grpAllSel = false;
  document.querySelectorAll('#groupMenu input').forEach(c => c.checked = false);
  selGroups = [];
  updateGroupDropdownLabel();
  updateFilterSevCounts();
  renderGroupList();
}}

function updateGroupDropdownLabel() {{
  const total = document.querySelectorAll('#groupMenu input').length;
  const btn = document.getElementById('groupDropdownBtn');
  if (selGroups.length === 0 || selGroups.length >= total) {{
    btn.textContent = '全部组别 ('+total+' 组)';
  }} else {{
    btn.textContent = '已选 '+selGroups.length+'/'+total+' 组';
  }}
}}

// 点击空白处关闭下拉
document.addEventListener('click', function(e) {{
  const dd = document.getElementById('groupDropdown');
  if (dd && !dd.contains(e.target)) {{
    document.getElementById('groupMenu').classList.remove('show');
  }}
  const pd = document.getElementById('phaseDropdown');
  if (pd && !pd.contains(e.target)) {{
    const pm = document.getElementById('phaseMenu');
    if (pm) pm.classList.remove('show');
  }}
  const pdt = document.getElementById('phaseDropdownTr');
  if (pdt && !pdt.contains(e.target)) {{
    const pmt = document.getElementById('phaseMenuTr');
    if (pmt) pmt.classList.remove('show');
  }}
}});

function filterByModel(items) {{
  return items.filter(d => modelOK(d));
}}

// ===== Tab 1 =====
function renderOverview() {{
  // 计划解决阶段（全局多选）联动：基集 = 机型/项目 ∩ 剔除状态 ∩ 阶段
  const phases = (selPhases || []);
  const filtered = DATA.ALL_DETAILS
    .filter(d => d.status !== '测试审核不通过关闭' && d.status !== '已取消')
    .filter(d => modelOK(d))
    .filter(d => phaseOK(d));
  const phaseTxt = phases.length ? (' · 已按计划解决阶段筛选：' + phases.join('、')) : '';
  const hint = document.getElementById('kpiPhaseHint');
  if (hint) {{
    if (phases.length) {{
      hint.innerHTML = '🎯 当前仅统计计划解决阶段 <b>' + phases.join('、') + '</b> 的缺陷' +
        '（在「各组缺陷统计 → 缺陷明细」切换） <span style="color:#1a237e;text-decoration:underline;cursor:pointer;" onclick="clearPhases()">清除筛选</span>';
      hint.style.display = 'block';
    }} else {{
      hint.style.display = 'none';
    }}
  }}
  let total=filtered.length, closedReview=0, toVerify=0;
  filtered.forEach(d => {{
    if(d.status==='已关闭'||d.status==='评审关闭'||d.status==='已解决') closedReview++;
    if(d.status==='已修复待验证') toVerify++;
  }});
  const unrepaired = total - closedReview - toVerify;
  const fixed = closedReview + toVerify;
  const fr = total>0?(fixed/total*100).toFixed(1):'0.0';
  const cr = total>0?(closedReview/total*100).toFixed(1):'0.0';
  document.getElementById('kpiGrid').innerHTML =
    `<div class="kpi-card" style="border-left:3px solid #43a047;"><div class="kpi-lbl">缺陷修复率</div><div class="kpi-val">${{fr}}%</div><div class="kpi-sub">(已关闭+评审关闭+已解决+已修复待验证)/总数${{phaseTxt}}</div></div>` +
    `<div class="kpi-card" style="border-left:3px solid #1a237e;"><div class="kpi-lbl">缺陷关闭率</div><div class="kpi-val">${{cr}}%</div><div class="kpi-sub">(已关闭+评审关闭+已解决)/总数${{phaseTxt}}</div></div>` +
    `<div class="kpi-card kpi-total"><div class="kpi-lbl">缺陷总数</div><div class="kpi-val">${{total}}</div><div class="kpi-sub">已剔除测试审核不通过关闭、已取消${{phaseTxt}}</div></div>` +
    `<div class="kpi-card kpi-unfixed"><div class="kpi-lbl">未修复缺陷</div><div class="kpi-val">${{unrepaired}}</div><div class="kpi-sub">总数−关闭类−已修复待验证（含已挂起）${{phaseTxt}}</div></div>` +
    `<div class="kpi-card kpi-fixed"><div class="kpi-lbl">已关闭+评审关闭+已解决</div><div class="kpi-val">${{closedReview}}</div><div class="kpi-sub">用于计算关闭率${{phaseTxt}}</div></div>` +
    `<div class="kpi-card kpi-fixed"><div class="kpi-lbl">已修复待验证</div><div class="kpi-val">${{toVerify}}</div><div class="kpi-sub">待验证修复${{phaseTxt}}</div></div>`;
}}

function toggleKpiNote(e) {{
  if (e) e.stopPropagation();
  // 用户主动操作 → 取消自动收起
  if (window._kpiNoteAutoTimer) {{ clearTimeout(window._kpiNoteAutoTimer); window._kpiNoteAutoTimer = null; }}
  const el = document.getElementById('kpiNote');
  const btn = document.querySelector('.kpi-meta-btn');
  if (el) {{
    const shown = el.classList.toggle('show');
    if (btn) btn.classList.toggle('open', shown);
  }}
}}

function maybeAutoShowKpiNote() {{
  // 当天（本机）首次打开看板时自动展开一次统计口径说明；看过则当天不再自动弹
  try {{
    const d = new Date();
    const today = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    if (localStorage.getItem('kpiNoteShownDate') === today) return;
    const note = document.getElementById('kpiNote');
    const btn = document.querySelector('.kpi-meta-btn');
    if (!note) return;
    note.classList.add('show');
    if (btn) btn.classList.add('open');
    localStorage.setItem('kpiNoteShownDate', today);
    // 12 秒后自动收起（期间用户若点击则取消）
    window._kpiNoteAutoTimer = setTimeout(function() {{
      if (note.classList.contains('show')) {{
        note.classList.remove('show');
        if (btn) btn.classList.remove('open');
      }}
    }}, 12000);
  }} catch (err) {{ /* localStorage 不可用（隐私模式等）时静默忽略 */ }}
}}

// ===== Tab 2 =====
function getSkillADetails() {{
  // 从全量数据中按 Skill A 规则 + 选中机型筛选
  const skillAStatuses = ['测试审核不通过关闭', '已修复待验证', '已关闭', '评审关闭'];
  const skillAModels = ['UN10', 'UN10R', 'UN10P', 'UN10RS'];
  return DATA.ALL_DETAILS.filter(d =>
    modelOK(d) &&
    skillAModels.includes(d.model) &&
    !skillAStatuses.includes(d.status)
  );
}}

// 堆叠条末端显示合计（各组未修复缺陷分布用）
const barTotalPlugin = {{
  id: 'barTotal',
  afterDatasetsDraw: function(chart) {{
    const opt = (chart.options.plugins && chart.options.plugins.barTotal) || {{}};
    if (opt.enabled === false) return;
    const ctx = chart.ctx;
    const horiz = chart.options.indexAxis === 'y';
    ctx.save();
    ctx.font = 'bold 11px "Microsoft YaHei","PingFang SC",sans-serif';
    ctx.fillStyle = '#37474f';
    ctx.textAlign = horiz ? 'left' : 'center';
    ctx.textBaseline = horiz ? 'middle' : 'bottom';
    const n = (chart.data.labels || []).length;
    for (let i = 0; i < n; i++) {{
      let total = 0, xMax = null, yy = null, xc = null, yTop = null;
      chart.data.datasets.forEach(function(ds, di) {{
        const meta = chart.getDatasetMeta(di);
        if (meta.hidden) return;
        const el = meta.data[i];
        if (!el) return;
        total += Number(ds.data[i]) || 0;
        if (horiz) {{
          const right = Math.max(el.x, el.base);
          if (xMax === null || right > xMax) xMax = right;
          if (yy === null) yy = el.y;
        }} else {{
          if (xc === null) xc = el.x;
          if (yTop === null || el.y < yTop) yTop = el.y;
        }}
      }});
      if (!total) continue;
      if (horiz) {{
        if (xMax === null) continue;
        ctx.fillText(total, xMax + 5, yy);
      }} else {{
        if (yTop === null) continue;
        ctx.fillText(total, xc, yTop - 4);
      }}
    }}
    ctx.restore();
  }}
}};

function renderGroupChart() {{
  const ctx = document.getElementById('groupChart').getContext('2d');
  // 口径与后端"未修复=总数−关闭类−已修复待验证"一致：已挂起计入未修复
  const unrepairedStatuses = ['开启', '修复中', '已分配', '正在审阅', '测试审核', '已拒绝', '已挂起'];
  // 数据源: 所有未修复项（按机型 + 计划解决阶段筛选）
  const filtered = DATA.ALL_DETAILS.filter(d =>
    modelOK(d) &&
    phaseOK(d) &&
    unrepairedStatuses.includes(d.status)
  );
  // 组名 → 组负责人（图上显示「组名-负责人」）
  const GROUP_LEADERS = {{
    'MCU组': '黄文潘',
    '基带设计组': '董鑫',
    'Framework组': '刘锐峰',
    'BSP及性能优化组': '唐朝',
    '专项技术组': '刘志强',
    '结构组': '赵林立',
    '通信技术部': '黄林欢',
    '驱动组': '霍耀光',
    '应用支持组主管': '朱其明',
    '安全组1': '苏建忠',
    '应用一组': '郭泽贤',
    '效能优化部': '崔龙龙',
    'EMV组1': '张辉权',
    '安全组2': '葛宇',
    'EMV组2': '郑泽圻',
    'EMV组主管': '郑泽圻',
    '应用软件测试组': '汤海燕'
  }};

  const groups = new Set(filtered.map(d => d.group).filter(Boolean));
  // 先统计每组三档严重程度，再按总数降序（水平图：从下往上画，故降序后第一名在最上方）
  const rows = Array.from(groups).map(function(g) {{
    const items = filtered.filter(function(d) {{ return d.group === g; }});
    const bySev = {{severe:0,norm:0,sug:0}};
    items.forEach(function(d) {{
      const s = d.severity||'';
      if (s.includes('致命') || s.includes('严重')) bySev.severe++;
      else if (s.includes('建议')) bySev.sug++;
      else bySev.norm++;
    }});
    // 组内实际缺陷责任人（去重），供无组负责人映射时兜底显示「组名-责任人」
    const persons = Array.from(new Set(items.map(function(d) {{ return ((d.personKey||d.person)||'').trim(); }}).filter(function(p) {{ return p && p !== 'nan'; }})));
    return {{ g:g, severe:bySev.severe, norm:bySev.norm, sug:bySev.sug,
             total: bySev.severe + bySev.norm + bySev.sug, persons:persons }};
  }});
  rows.sort(function(a, b) {{ return b.total - a.total; }});   // 数量从多到少
  // 标题处显示未修复缺陷总数（随筛选变化）
  const _gtEl = document.getElementById('groupChartTotal');
  if (_gtEl) {{
    const _grand = rows.reduce(function(s, r) {{ return s + r.total; }}, 0);
    _gtEl.textContent = '未修复合计 ' + _grand + ' 条';
  }}
  const labels = rows.map(function(r) {{
    if (GROUP_LEADERS[r.g]) return r.g + '-' + GROUP_LEADERS[r.g];
    if (r.persons.length > 0) return r.g + '-' + r.persons.join('/');
    return r.g;
  }});
  const severeVals = rows.map(function(r) {{ return r.severe; }});
  const normalVals = rows.map(function(r) {{ return r.norm; }});
  const suggestVals = rows.map(function(r) {{ return r.sug; }});
  // 容器高度随组数自适应（每组约 26px），避免组多时柱子挤在一起
  const _gcWrap = ctx.canvas.parentElement;
  if (_gcWrap) _gcWrap.style.height = Math.max(320, rows.length * 26) + 'px';

  if(groupChart) groupChart.destroy();
  groupChart = new Chart(ctx, {{
    type:'bar', data:{{
      labels,
      datasets:[
        {{ label:'严重', data:severeVals, backgroundColor:'#D32F2F', borderColor:'#B71C1C', borderWidth:1, borderRadius:0, stack:'grp' }},
        {{ label:'一般', data:normalVals, backgroundColor:'#1976D2', borderColor:'#0D47A1', borderWidth:1, borderRadius:0, stack:'grp' }},
        {{ label:'优化建议', data:suggestVals, backgroundColor:'#388E3C', borderColor:'#1B5E20', borderWidth:1, borderRadius:4, stack:'grp' }}
      ]
    }},
    options:{{
      responsive:true, maintainAspectRatio:false, indexAxis:'y',
      plugins:{{
        legend:{{position:'top',labels:{{usePointStyle:true,padding:12,font:{{size:10}}}}}},
        tooltip:{{ backgroundColor:'rgba(0,0,0,.8)', padding:10, cornerRadius:6 }},
        datalabels:{{
          anchor:'center',color:'#fff',font:{{weight:'bold',size:9}},
          formatter:function(v){{ return v>0?v:''; }}
        }},
        barTotal:{{ enabled:true }}
      }},
      layout:{{ padding:{{ right:28 }} }},
      scales:{{
        x:{{ stacked:true, beginAtZero:true, ticks:{{stepSize:1,font:{{size:11}}}}, grid:{{color:'rgba(0,0,0,.06)'}} }},
        y:{{ stacked:true, ticks:{{font:{{size:11}}}}, grid:{{display:false}} }}
      }}
    }},
    plugins: [ChartDataLabels, barTotalPlugin]
  }});
  updateGroupSelectCounts(filtered);
}}

function updateGroupSelectCounts(filtered) {{
  // 更新未关闭缺陷状态的选项计数：基集 = 阶段筛选 + 仅未关闭
  const all = grpApplyScope(grpBase(), 'open');
  const toVerify = all.filter(d => d.status === '已修复待验证').length;
  const unfixed = all.length - toVerify;
  const st = document.getElementById('statusFilter');
  if (st) {{
    st.options[0].textContent = `未关闭缺陷状态：全部 (${{all.length}} 条)`;
    st.options[1].textContent = `未关闭缺陷状态：未修复 (${{unfixed}} 条)`;
    st.options[2].textContent = `未关闭缺陷状态：已修复待验证 (${{toVerify}} 条)`;
  }}
  // 组别筛选 - 已改为多选，不再需要"全部组别"选项
  updateFilterSevCounts();
}}

function updateFilterSevCounts() {{
  // 缺陷明细基集（含阶段 / 全部缺陷状态 / 未关闭缺陷状态）
  const scope = grpScopeValue();
  let items = grpApplyStatus(grpApplyScope(grpBase(), scope), scope);
  // 应用组别筛选（含"其他"兜底）
  if (selGroups.length > 0) {{
    const knownGroups = new Set(DATA.GROUPS.map(g => g.name));
    items = items.filter(d => selGroups.includes(d.group) || (selGroups.includes('其他') && !knownGroups.has(d.group)));
  }}
  const sv = document.getElementById('severitySelect');
  const sc = {{}};
  items.forEach(d => {{
    const s = d.severity||'';
    if(s.includes('致命')||s.includes('严重')) sc['严重']=(sc['严重']||0)+1;
    else if(s.includes('建议')) sc['优化建议']=(sc['优化建议']||0)+1;
    else sc['一般']=(sc['一般']||0)+1;
  }});
  sv.options[0].textContent = `缺陷等级：全部 (${{(sc['严重']||0)+(sc['一般']||0)+(sc['优化建议']||0)}} 条)`;
  sv.options[1].textContent = `缺陷等级：严重 (${{sc['严重']||0}} 条)`;
  sv.options[2].textContent = `缺陷等级：一般 (${{sc['一般']||0}} 条)`;
  sv.options[3].textContent = `缺陷等级：优化建议 (${{sc['优化建议']||0}} 条)`;
}}

function getFilteredDetails() {{
  // 与 renderGroupList 相同的完整筛选逻辑（机型/阶段/状态范围/未关闭状态/组别/缺陷等级）
  const scope = grpScopeValue();
  let items = grpApplyStatus(grpApplyScope(grpBase(), scope), scope);
  if (selGroups.length > 0) {{
    const knownGroups = new Set(DATA.GROUPS.map(g => g.name));
    items = items.filter(d => {{
      if (selGroups.includes('其他') && !knownGroups.has(d.group)) return true;
      return selGroups.includes(d.group);
    }});
  }}
  const sevFilter = document.getElementById('severitySelect').value;
  if (sevFilter === '严重') items = items.filter(d => (d.severity||'').includes('致命')||(d.severity||'').includes('严重'));
  else if (sevFilter === '一般') items = items.filter(d => (d.severity||'').includes('一般')||(!(d.severity||'').includes('致命')&&!(d.severity||'').includes('严重')&&!(d.severity||'').includes('建议')));
  else if (sevFilter === '优化建议') items = items.filter(d => (d.severity||'').includes('建议'));
  return items;
}}

function renderGroupList() {{
  const items = getFilteredDetails();
  document.getElementById('listCount').textContent = `共 ${{items.length}} 条`;
  document.getElementById('listBody').innerHTML = '';
  items.slice(0,200).forEach(d => {{
    const sc = d.severity&&d.severity.includes('A')?'tag-sA':d.severity&&d.severity.includes('B')?'tag-sB':d.severity&&d.severity.includes('C')?'tag-sC':d.severity&&d.severity.includes('D')?'tag-sD':'';
    const stc = d.status==='已关闭'?'tag-st-closed':['已修复待验证','已解决'].includes(d.status)?'tag-st-fixed':'tag-st-open';
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><small>${{d.id}}</small></td><td style="max-width:300px;word-break:break-all;"><span title="${{d.name.replace(/"/g,'&quot;')}}">${{d.name}}</span></td><td style="white-space:nowrap;"><small>${{d.person}}</small></td><td><small>${{d.model}}</small></td><td style="white-space:nowrap;"><span class="tag ${{stc}}">${{d.status}}</span></td><td style="white-space:nowrap;"><span class="tag ${{sc}}">${{d.severity||''}}</span></td><td style="white-space:nowrap;"><small>${{d.resolvePhase||'未填写'}}</small></td>`;
    document.getElementById('listBody').appendChild(tr);
  }});
  if(items.length>200) {{
    const tr = document.createElement('tr');
    tr.innerHTML = `<td colspan="7" style="text-align:center;color:#999;">仅显示前 200 条，共 ${{items.length}} 条</td>`;
    document.getElementById('listBody').appendChild(tr);
  }}
}}

function exportGroupDetails() {{
  const items = getFilteredDetails();
  if (items.length === 0) {{
    alert('当前筛选条件下没有可导出的明细');
    return;
  }}
  if (typeof XLSX === 'undefined') {{
    alert('导出组件未加载（xlsx 库），请检查网络后重试，或改用内网地址访问');
    return;
  }}
  const rows = items.map(d => ({{
    '问题编号': d.id,
    '问题描述': d.name,
    '责任人': d.person,
    '机型': d.model,
    '问题状态': d.status,
    '缺陷等级': d.severity || '',
    '测试轮数': d.rawRound || '',
    '计划解决阶段': d.resolvePhase || '',
    '组别': d.group || ''
  }}));
  const ws = XLSX.utils.json_to_sheet(rows);
  // 设置列宽
  ws['!cols'] = [
    {{wch:16}},{{wch:50}},{{wch:12}},{{wch:12}},{{wch:14}},{{wch:10}},{{wch:12}},{{wch:14}},{{wch:16}}
  ];
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, '缺陷明细');
  XLSX.writeFile(wb, '缺陷明细.xlsx');
}}

// ===== 负责人近5天走势（Tab: persons） =====
const PERSON_EXCLUDE_STATUSES = ['测试审核不通过关闭', '已修复待验证', '已关闭', '评审关闭', '已解决', '已取消'];
// 高饱和鲜艳调色板，用于区分不同责任人（按索引循环取色）
const PERSON_COLORS = [
  '#e53935','#1e88e5','#43a047','#f4511e','#8e24aa',
  '#fb8c00','#00acc1','#c0ca33','#6d4c41','#5e35b1',
  '#3949ab','#d81b60','#00897b','#fdd835','#7cb342',
  '#f06292','#039be5','#c2185b','#7b1fa2','#558b2f'
];

function getPersonGroupCounts() {{
  // 与走势图同口径（Skill A）：机型∈所选UN10系列，剔除 EXCLUDE_STATUS
  const activeModels = getActiveModels();
  const counts = {{}};
  DATA.ALL_DETAILS.forEach(d => {{
    if (activeModels.includes(d.model) && !PERSON_EXCLUDE_STATUSES.includes(d.status)) {{
      counts[d.group] = (counts[d.group] || 0) + 1;
    }}
  }});
  return counts;
}}

function updatePersonGroupSelect(counts) {{
  const sel = document.getElementById('personGroupSelect');
  const prev = sel.value;
  sel.innerHTML = '';
  // 始终保留"全部组别"选项
  const allOpt = document.createElement('option');
  allOpt.value = '';
  allOpt.textContent = '全部组别';
  sel.appendChild(allOpt);
  DATA.GROUPS.forEach(g => {{
    const cnt = counts[g.name] || 0;
    if (cnt <= 0) return;
    const opt = document.createElement('option');
    opt.value = g.name;
    opt.textContent = g.name + '（' + cnt + '条）';
    sel.appendChild(opt);
  }});
  if (sel.options.length > 0) {{
    sel.value = Array.from(sel.options).some(o => o.value === prev) ? prev : '';
  }}
}}

function initPersonGroupSelect() {{
  updatePersonGroupSelect(getPersonGroupCounts());
}}

function _trendModelFilter() {{
  // 机型维度的筛选集合（不受"项目→机型"收窄影响）
  return (selModels && selModels.length > 0) ? selModels : (DATA.MODELS || []);
}}

function aggregatePersonTrend() {{
  // 未选项目 → 按机型聚合 byModel；已选项目 → 按 项目(∩机型) 精确聚合 byProjectModel
  // 已选计划解决阶段 → 改走 byPhaseModel / byPhaseProjectModel（按阶段分区，再合并到人）
  const pt = DATA.PERSON_TREND || {{}};
  const allowed = _trendModelFilter();
  const phases = selPhases || [];
  const byPerson = {{}};
  const merge = function(pc) {{
    Object.keys(pc).forEach(function(p) {{
      if (!byPerson[p]) byPerson[p] = pc[p].slice();
      else pc[p].forEach(function(v, i) {{ byPerson[p][i] = (byPerson[p][i] || 0) + v; }});
    }});
  }};
  if (phases.length) {{
    if (selProjects.length > 0 && pt.byPhaseProjectModel) {{
      phases.forEach(function(ph) {{
        const projMap = pt.byPhaseProjectModel[ph] || {{}};
        selProjects.forEach(function(proj) {{
          const byM = projMap[proj];
          if (!byM) return;
          Object.keys(byM).forEach(function(m) {{
            if (allowed.length && allowed.indexOf(m) === -1) return;
            merge(byM[m]);
          }});
        }});
      }});
      return byPerson;
    }}
    const phaseModel = pt.byPhaseModel || {{}};
    phases.forEach(function(ph) {{
      const byM = phaseModel[ph] || {{}};
      const models = allowed.length ? allowed : Object.keys(byM);
      models.forEach(function(m) {{ if (byM[m]) merge(byM[m]); }});
    }});
    return byPerson;
  }}
  if (selProjects.length > 0 && pt.byProjectModel) {{
    selProjects.forEach(function(proj) {{
      const byM = pt.byProjectModel[proj];
      if (!byM) return;
      Object.keys(byM).forEach(function(m) {{
        if (allowed.length && allowed.indexOf(m) === -1) return;
        merge(byM[m]);
      }});
    }});
    return byPerson;
  }}
  const byModel = pt.byModel || {{}};
  const models = allowed.length ? allowed : Object.keys(byModel);
  models.forEach(function(m) {{ if (byModel[m]) merge(byModel[m]); }});
  return byPerson;
}}

function aggregatePersonBarTrend() {{
  // 按所选机型聚合 bySevModel / 按所选项目聚合 bySevProjectModel → 每人【最新一天】的 严重/一般/优化建议
  // 已选计划解决阶段 → 走 byPhaseSevModel / byPhaseSevProjectModel
  const pt = DATA.PERSON_TREND || {{}};
  const allowed = _trendModelFilter();
  const phases = selPhases || [];
  const out = {{}};
  const sevKeys = ['严重', '一般', '优化建议'];
  const addSev = function(pc) {{
    Object.keys(pc).forEach(function(p) {{
      if (!out[p]) out[p] = {{ 严重: 0, 一般: 0, 优化建议: 0 }};
      sevKeys.forEach(function(k) {{
        const arr = pc[p][k] || [];
        out[p][k] += arr.length > 0 ? (arr[arr.length - 1] || 0) : 0;
      }});
    }});
  }};
  if (phases.length) {{
    if (selProjects.length > 0 && pt.byPhaseSevProjectModel) {{
      phases.forEach(function(ph) {{
        const projMap = pt.byPhaseSevProjectModel[ph] || {{}};
        selProjects.forEach(function(proj) {{
          const byM = projMap[proj];
          if (!byM) return;
          Object.keys(byM).forEach(function(m) {{
            if (allowed.length && allowed.indexOf(m) === -1) return;
            addSev(byM[m]);
          }});
        }});
      }});
      return out;
    }}
    const pm = pt.byPhaseSevModel || {{}};
    phases.forEach(function(ph) {{
      const byM = pm[ph] || {{}};
      const models = allowed.length ? allowed : Object.keys(byM);
      models.forEach(function(m) {{ if (byM[m]) addSev(byM[m]); }});
    }});
    return out;
  }}
  if (selProjects.length > 0 && pt.bySevProjectModel) {{
    selProjects.forEach(function(proj) {{
      const byM = pt.bySevProjectModel[proj];
      if (!byM) return;
      Object.keys(byM).forEach(function(m) {{
        if (allowed.length && allowed.indexOf(m) === -1) return;
        addSev(byM[m]);
      }});
    }});
    return out;
  }}
  const bySevModel = pt.bySevModel || {{}};
  const models = allowed.length ? allowed : Object.keys(bySevModel);
  models.forEach(function(m) {{ if (bySevModel[m]) addSev(bySevModel[m]); }});
  return out;
}}
let personSortDir = 'desc'; // 表格排序方向
let personSortKey = 'count'; // 当前排序列：'count'按负责人最新一天数量 | 'group'按组总数

function togglePersonSort(key) {{
  if (key === personSortKey) {{
    personSortDir = personSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    personSortKey = key;
    personSortDir = 'desc';
  }}
  renderPersonTrend();
}}

function aggregateGroupTrend() {{
  // 组视图：缺陷级按组聚合（与「各组未修复缺陷分布」同口径：整条缺陷只计一次）
  const pt = DATA.PERSON_TREND || {{}};
  const allowed = _trendModelFilter();
  const phases = selPhases || [];
  const out = {{}};
  const merge = function(gc) {{
    Object.keys(gc).forEach(function(g) {{
      if (!out[g]) out[g] = gc[g].slice();
      else gc[g].forEach(function(v, i) {{ out[g][i] = (out[g][i] || 0) + v; }});
    }});
  }};
  if (phases.length) {{
    if (selProjects.length > 0 && pt.byPhaseProjectGroupModel) {{
      phases.forEach(function(ph) {{
        const projMap = pt.byPhaseProjectGroupModel[ph] || {{}};
        selProjects.forEach(function(proj) {{
          const byM = projMap[proj];
          if (!byM) return;
          Object.keys(byM).forEach(function(m) {{
            if (allowed.length && allowed.indexOf(m) === -1) return;
            merge(byM[m]);
          }});
        }});
      }});
      return out;
    }}
    const pm = pt.byPhaseGroupModel || {{}};
    phases.forEach(function(ph) {{
      const byM = pm[ph] || {{}};
      const models = allowed.length ? allowed : Object.keys(byM);
      models.forEach(function(m) {{ if (byM[m]) merge(byM[m]); }});
    }});
    return out;
  }}
  if (selProjects.length > 0 && pt.byProjectGroupModel) {{
    selProjects.forEach(function(proj) {{
      const byM = pt.byProjectGroupModel[proj];
      if (!byM) return;
      Object.keys(byM).forEach(function(m) {{
        if (allowed.length && allowed.indexOf(m) === -1) return;
        merge(byM[m]);
      }});
    }});
    return out;
  }}
  const byModel = pt.byGroupModel || {{}};
  const models = allowed.length ? allowed : Object.keys(byModel);
  models.forEach(function(m) {{ if (byModel[m]) merge(byModel[m]); }});
  return out;
}}

function renderPersonTrend() {{
  const dates = (DATA.PERSON_TREND && DATA.PERSON_TREND.dates) ? DATA.PERSON_TREND.dates : [];
  const labels = dates.map(d => d.label);
  const byPerson = aggregatePersonTrend();
  const sevAgg = aggregatePersonBarTrend(); // 每人最新一天 严重/一般/优化建议
  // 下拉随所选机型更新（保留当前选择）
  updatePersonGroupSelect(getPersonGroupCounts());
  const sel = document.getElementById('personGroupSelect');
  const groupName = sel ? sel.value : '';
  const isAll = groupName === '';
  const group = isAll ? null : DATA.GROUPS.find(g => g.name === groupName);
  const members = group ? group.members : [];

  // 人员范围：全部组别=所有近5天有数据的人；选组=组内成员
  const allKeys = isAll ? Object.keys(byPerson) : members.filter(m => m && m !== 'nan');
  // 仅保留近5天有缺陷数量（合计>0）的负责人
  const personKeys = allKeys.filter(p => {{
    const counts = byPerson[p] || [];
    return counts.reduce((a, b) => a + (b || 0), 0) > 0;
  }});
  // 每人最新一天数量（排序键）
  const lastVal = p => {{ const c = byPerson[p] || []; return c[c.length - 1] || 0; }};
  const gOf = p => isAll ? matchGroup(p) : groupName;
  personKeys.sort((a, b) => personSortDir === 'desc' ? lastVal(b) - lastVal(a) : lastVal(a) - lastVal(b));

  // 表格
  const arrow = personSortDir === 'desc' ? '▼' : '▲';
  const thead = document.querySelector('#personTrendTable thead');
  const tbody = document.querySelector('#personTrendTable tbody');
  let headHtml = '<tr>' +
    `<th style="cursor:pointer;user-select:none;white-space:nowrap;" onclick="togglePersonSort('count')">负责人 <span style="color:${{personSortKey==='count' ? '#1a237e' : '#bbb'}};font-size:10px;">${{personSortKey==='count' ? arrow : '▼'}}</span></th>` +
    `<th style="cursor:pointer;user-select:none;white-space:nowrap;" onclick="togglePersonSort('group')">所属组 <span style="color:${{personSortKey==='group' ? '#1a237e' : '#bbb'}};font-size:10px;">${{personSortKey==='group' ? arrow : '▼'}}</span></th>`;
  dates.forEach(d => {{ headHtml += `<th>${{d.label}}</th>`; }});
  headHtml += '</tr>';
  thead.innerHTML = headHtml;
  let bodyHtml = '';
  if (personSortKey === 'group') {{
    // 组视图：缺陷级按组聚合（整条缺陷只计一次，与「各组未修复缺陷分布」数字一致）
    const groupDaily = aggregateGroupTrend();
    const groups = Object.keys(groupDaily).filter(g => (groupDaily[g] || []).reduce((a, b) => a + (b || 0), 0) > 0).sort((a, b) => {{
      const la = groupDaily[a][groupDaily[a].length - 1] || 0;
      const lb = groupDaily[b][groupDaily[b].length - 1] || 0;
      return personSortDir === 'desc' ? lb - la : la - lb;
    }});
    groups.forEach(g => {{
      const counts = groupDaily[g];
      bodyHtml += `<tr><td style="color:#bbb;">/</td><td style="white-space:nowrap;font-weight:600;color:#1a237e;">🗂 ${{g}}</td>`;
      dates.forEach((_, i) => {{
        const c = counts[i] || 0;
        const isLast = i === dates.length - 1;
        bodyHtml += `<td style="${{isLast ? 'font-weight:700;color:#e65100;background:#fff3e0;' : (c>0 ? 'font-weight:600;color:#e65100;' : '')}}">${{c}}</td>`;
      }});
      bodyHtml += '</tr>';
    }});
    if (groups.length === 0) {{
      bodyHtml = '<tr><td colspan="' + (dates.length+2) + '" style="text-align:center;color:#999;">所选机型下暂无数据</td></tr>';
    }}
  }} else {{
    // 个人视图：负责人 | 所属组 | 5天日期列（最新一天高亮）
    personKeys.forEach(p => {{
      const counts = byPerson[p] || dates.map(() => 0);
      const gname = gOf(p);
      bodyHtml += `<tr><td style="white-space:nowrap;font-weight:500;">${{p}}</td><td style="color:#666;">${{gname}}</td>`;
      dates.forEach((_, i) => {{
        const c = counts[i] || 0;
        const isLast = i === dates.length - 1;
        bodyHtml += `<td style="${{isLast ? 'font-weight:700;color:#e65100;background:#fff3e0;' : (c>0 ? 'font-weight:600;color:#e65100;' : '')}}">${{c}}</td>`;
      }});
      bodyHtml += '</tr>';
    }});
    if (personKeys.length === 0) {{
      bodyHtml = '<tr><td colspan="' + (dates.length+2) + '" style="text-align:center;color:#999;">' + (isAll ? '所选机型下暂无有缺陷的负责人' : '该组暂无成员数据') + '</td></tr>';
    }}
  }}
  tbody.innerHTML = bodyHtml;

  // 走势图：仅选组时显示（全部组别线太多，隐藏）
  const lineWrap = document.getElementById('personLineWrap');
  if (isAll) {{
    if (personChart) personChart.destroy();
    lineWrap.style.display = 'none';
  }} else {{
    lineWrap.style.display = 'block';
    const ctx = document.getElementById('personChart').getContext('2d');
    if (personChart) personChart.destroy();
    if (labels.length > 0 && personKeys.length > 0) {{
      const datasets = personKeys.map((p, i) => {{
        const counts = byPerson[p] || dates.map(() => 0);
        return {{
          label: p,
          data: counts,
          borderColor: PERSON_COLORS[i % PERSON_COLORS.length],
          backgroundColor: 'rgba(0,0,0,0)',
          tension: .3,
          pointRadius: 3,
          pointHoverRadius: 5,
          borderWidth: 2.5,
          spanGaps: true
        }};
      }});
      personChart = new Chart(ctx, {{
        type: 'line',
        data: {{ labels, datasets }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          interaction: {{ mode: 'index', intersect: false }},
          plugins: {{
            legend: {{ position: 'bottom', labels: {{ usePointStyle: true, boxWidth: 8, padding: 8, font: {{ size: 10 }} }} }},
            tooltip: {{ backgroundColor: 'rgba(0,0,0,.8)', padding: 10, cornerRadius: 6 }},
            datalabels: {{ display: false }}
          }},
          scales: {{
            y: {{ beginAtZero: true, ticks: {{ stepSize: 1, font: {{ size: 11 }} }}, grid: {{ color: 'rgba(0,0,0,.06)' }} }},
            x: {{ ticks: {{ font: {{ size: 11 }} }}, grid: {{ display: false }} }}
          }}
        }}
      }});
    }}
  }}

  // 柱状图（最新一天，堆叠）
  document.querySelector('#personBarWrap h3').innerHTML = isAll
    ? '📊 负责人缺陷数量排行 <small style="color:#999;font-weight:400;">（全部组别，最新一天，按数量降序，TOP 20）</small>'
    : '📊 组内各负责人缺陷数量 <small style="color:#999;font-weight:400;">（最新一天，按严重程度堆叠）</small>';
  const barData = personKeys.map(p => {{
    const sv = sevAgg[p] || {{ 严重: 0, 一般: 0, 优化建议: 0 }};
    return {{
      name: p,
      sev: sv['严重'] || 0,
      norm: sv['一般'] || 0,
      sug: sv['优化建议'] || 0,
      value: (sv['严重'] || 0) + (sv['一般'] || 0) + (sv['优化建议'] || 0)
    }};
  }}).filter(d => d.value > 0).sort((a, b) => b.value - a.value);
  // 排行模式人数很多：取 TOP 20（其余见左侧表格），否则名字排不开
  renderPersonBarChart(isAll && barData.length > 20 ? barData.slice(0, 20) : barData);

  // 根据表格高度自适应布局：表格矮→左2右1，表格高→左1右2
  relayoutPerson();
}}

function downloadPNG(chartId, prefix) {{
  const chart = chartId === 'personChart' ? personChart : personBarChart;
  if (!chart) {{ alert('暂无图表数据可导出'); return; }}
  const url = chart.toBase64Image('image/png', 2);
  const now = new Date();
  const ts = now.getFullYear() + String(now.getMonth()+1).padStart(2,'0') + String(now.getDate()).padStart(2,'0') + '_' + String(now.getHours()).padStart(2,'0') + String(now.getMinutes()).padStart(2,'0');
  const a = document.createElement('a');
  a.href = url;
  a.download = prefix + '_' + ts + '.png';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}}

function downloadTablePNG() {{
  // 负责人数量表格导出 PNG（SVG foreignObject → Canvas，无外部依赖）
  const table = document.getElementById('personTrendTable');
  if (!table || !table.tBodies[0] || table.tBodies[0].rows.length === 0) {{ alert('暂无表格数据可导出'); return; }}
  const clone = table.cloneNode(true);
  // 内联关键样式（克隆节点脱离页面样式表）
  clone.style.cssText = 'border-collapse:collapse;font-size:12px;width:auto;background:#fff;font-family:Microsoft YaHei,sans-serif;';
  clone.querySelectorAll('th').forEach(el => {{
    const ex = el.getAttribute('style') || '';
    el.style.cssText = ex + ';background:#1a237e;color:#fff;padding:6px 10px;text-align:center;border:1px solid #3f51b5;font-weight:600;white-space:nowrap;';
  }});
  clone.querySelectorAll('td').forEach(el => {{
    const ex = el.getAttribute('style') || '';
    el.style.cssText = ex + ';padding:5px 10px;text-align:center;border:1px solid #e0e0e0;white-space:nowrap;';
  }});
  // 组标题行（背景已内联在行上）与最新一天高亮保留
  const wrapper = '<div xmlns="http://www.w3.org/1999/xhtml" style="background:#fff;padding:14px;">' + clone.outerHTML + '</div>';
  const w = table.offsetWidth + 28;
  const h = table.offsetHeight + 28;
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h + '"><foreignObject width="100%" height="100%">' + wrapper + '</foreignObject></svg>';
  const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  const img = new Image();
  img.onload = function() {{
    const canvas = document.createElement('canvas');
    canvas.width = w * 2;
    canvas.height = h * 2;
    const cctx = canvas.getContext('2d');
    cctx.scale(2, 2);
    cctx.drawImage(img, 0, 0);
    const now = new Date();
    const ts = now.getFullYear() + String(now.getMonth()+1).padStart(2,'0') + String(now.getDate()).padStart(2,'0') + '_' + String(now.getHours()).padStart(2,'0') + String(now.getMinutes()).padStart(2,'0');
    const a = document.createElement('a');
    a.href = canvas.toDataURL('image/png');
    a.download = '负责人数量表_' + ts + '.png';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }};
  img.onerror = function() {{ alert('导出失败，请重试'); }};
  img.src = url;
}}

function renderPersonBarChart(barData) {{
  const canvas = document.getElementById('personBarChart');
  const ctxBar = canvas.getContext('2d');
  if (personBarChart) personBarChart.destroy();
  const wrap = canvas.parentElement;
  if (!barData || barData.length === 0) {{
    if (wrap) wrap.style.height = '250px';
    return;
  }}
  // 人数多（排行模式）→ 横向条形图：每人一行，名字能完整显示；人数少（单组）→ 竖向堆叠
  const horiz = barData.length > 10;
  if (wrap) wrap.style.height = (horiz ? Math.max(250, barData.length * 22 + 46) : 300) + 'px';
  const dsList = [
    {{ label: '严重', data: barData.map(d => d.sev), backgroundColor: '#D32F2F', borderColor: '#B71C1C', borderWidth: 1, borderRadius: 0, stack: 'psev' }},
    {{ label: '一般', data: barData.map(d => d.norm), backgroundColor: '#1976D2', borderColor: '#0D47A1', borderWidth: 1, borderRadius: 0, stack: 'psev' }},
    {{ label: '优化建议', data: barData.map(d => d.sug), backgroundColor: '#388E3C', borderColor: '#1B5E20', borderWidth: 1, borderRadius: 4, stack: 'psev' }}
  ];
  personBarChart = new Chart(ctxBar, {{
    type: 'bar',
    data: {{ labels: barData.map(d => d.name), datasets: dsList }},
    options: {{
      indexAxis: horiz ? 'y' : 'x',
      responsive: true,
      maintainAspectRatio: false,
      plugins: {{
        legend: {{ position: 'top', labels: {{ usePointStyle: true, boxWidth: 8, padding: 10, font: {{ size: 10 }} }} }},
        tooltip: {{ backgroundColor: 'rgba(0,0,0,.8)', padding: 10, cornerRadius: 6, callbacks: {{ label: function(ctx) {{ return ctx.dataset.label + ': ' + ctx.parsed[ctx.parsed.x !== undefined && horiz ? 'x' : 'y']; }} }} }},
        datalabels: {{
          anchor: 'center',
          align: 'center',
          color: '#fff',
          font: {{ weight: 'bold', size: 9 }},
          formatter: function(v) {{ return v > 0 ? v : ''; }}
        }},
        barTotal: {{ enabled: true }}
      }},
      layout: {{ padding: {{ top: 16, right: horiz ? 30 : 8 }} }},
      scales: horiz ? {{
        x: {{ stacked: true, beginAtZero: true, ticks: {{ stepSize: 1, font: {{ size: 10 }} }}, grid: {{ color: 'rgba(0,0,0,.06)' }} }},
        y: {{ stacked: true, ticks: {{ font: {{ size: 11 }}, autoSkip: false, color: '#37474f' }}, grid: {{ display: false }} }}
      }} : {{
        x: {{ stacked: true, ticks: {{ font: {{ size: 10 }}, autoSkip: false, maxRotation: 45, minRotation: 0 }}, grid: {{ display: false }} }},
        y: {{ stacked: true, beginAtZero: true, ticks: {{ stepSize: 1, font: {{ size: 10 }} }}, grid: {{ color: 'rgba(0,0,0,.06)' }} }}
      }}
    }},
    plugins: [ChartDataLabels, barTotalPlugin]
  }});
}}

function relayoutPerson() {{
  const panel = document.getElementById('panel-persons');
  if (!panel || !panel.classList.contains('active')) return; // 面板隐藏时无法测量高度
  const tableWrap = document.getElementById('personTableWrap');
  const lineWrap = document.getElementById('personLineWrap');
  const barWrap = document.getElementById('personBarWrap');
  const leftCol = document.getElementById('personLeftCol');
  const rightCol = document.getElementById('personRightCol');
  const tableH = tableWrap.scrollHeight;
  const isAll = (document.getElementById('personGroupSelect').value === '');
  if (isAll) {{
    // 全部组别：无走势图，表格左、柱状图右
    lineWrap.style.display = 'none';
    if (barWrap.parentNode !== rightCol) rightCol.appendChild(barWrap);
    return;
  }}
  lineWrap.style.display = 'block';
  if (tableH <= 330) {{
    // 表格矮：走势图放左列（表格下方），右列只留柱状图
    if (lineWrap.parentNode !== leftCol) leftCol.appendChild(lineWrap);
    if (barWrap.parentNode !== rightCol) rightCol.appendChild(barWrap);
  }} else {{
    // 表格高：走势图放右列顶部（柱状图之前），左列只留表格
    if (lineWrap.parentNode !== rightCol) rightCol.insertBefore(lineWrap, barWrap);
  }}
  if (personChart) personChart.resize();
}}

// ===== Tab 3 =====
function renderTrend() {{
  if(DATA.TREND.length===0) return;
  const ctx = document.getElementById('trendChart').getContext('2d');
  const labels = DATA.TREND.map(t => t.label);
  // 根据选中机型（含所属项目联动）+ 计划解决阶段 动态计算
  const activeModels = getActiveModels();
  const useModelFilter = activeModels.length > 0 && activeModels.length < DATA.MODELS.length;
  const phases = selPhases || [];
  const usePhaseFilter = phases.length > 0;
  // 取某天的 t/c/v（按机型×阶段聚合；无筛选时用预聚合的 all_* 值）
  const dayAgg = function (t) {{
    let total = 0, closed = 0, toVerify = 0;
    if (!usePhaseFilter) {{
      if (!useModelFilter) return null;   // 用预聚合
      activeModels.forEach(m => {{
        const md = t.md[m];
        if (md) {{ total += md.t; closed += md.c; toVerify += md.v; }}
      }});
      return {{ total, closed, toVerify }};
    }}
    const pd = t.pd || {{}};
    const models = useModelFilter ? activeModels : Object.keys(t.md || {{}});
    phases.forEach(ph => {{
      const byM = pd[ph];
      if (!byM) return;
      models.forEach(m => {{
        const md = byM[m];
        if (md) {{ total += md.t; closed += md.c; toVerify += md.v; }}
      }});
    }});
    return {{ total, closed, toVerify }};
  }};
  const fixRates = DATA.TREND.map(t => {{
    const a = dayAgg(t);
    if (!a) return t.all_fix;
    return a.total > 0 ? (a.closed + a.toVerify) / a.total * 100 : 0;
  }});
  const closeRates = DATA.TREND.map(t => {{
    const a = dayAgg(t);
    if (!a) return t.all_close;
    return a.total > 0 ? a.closed / a.total * 100 : 0;
  }});
  const totals = DATA.TREND.map(t => {{
    const a = dayAgg(t);
    if (!a) return t.all_total;
    return a.total;
  }});
  if(trendChart) trendChart.destroy();
  trendChart = new Chart(ctx, {{
    type:'line',
    data:{{
      labels,
      datasets:[
        {{ label:'修复率 (%)', data:fixRates, borderColor:'#43a047', backgroundColor:'rgba(67,160,71,.1)', fill:true, tension:.3, pointRadius:4, pointHoverRadius:6, borderWidth:2 }},
        {{ label:'关闭率 (%)', data:closeRates, borderColor:'#1a237e', backgroundColor:'rgba(26,35,126,.1)', fill:true, tension:.3, pointRadius:4, pointHoverRadius:6, borderWidth:2 }},
        {{ label:'缺陷总数', data:totals, borderColor:'#f57f17', backgroundColor:'rgba(245,127,23,.1)', fill:true, tension:.3, pointRadius:3, pointHoverRadius:5, borderWidth:1.5, yAxisID:'y1' }}
      ]
    }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      interaction:{{ mode:'index', intersect:false }},
      plugins:{{
        legend:{{ position:'top', labels:{{ font:{{size:12}}, padding:16 }} }},
        tooltip:{{ backgroundColor:'rgba(0,0,0,.8)', padding:12, cornerRadius:6, callbacks:{{ label:function(ctx){{ return ctx.dataset.label+': '+ctx.parsed.y.toFixed(1)+(ctx.dataset.label.includes('率')?'%':''); }} }} }}
      }},
      scales:{{
        y:{{ min:30, max:100, position:'left', title:{{display:true,text:'百分比 (%)',font:{{size:11}}}}, ticks:{{font:{{size:11}},callback:v=>v+'%'}}, grid:{{color:'rgba(0,0,0,.06)'}} }},
        y1:{{ beginAtZero:true, position:'right', title:{{display:true,text:'缺陷数量',font:{{size:11}}}}, grid:{{display:false}}, ticks:{{font:{{size:11}}}} }},
        x:{{ ticks:{{font:{{size:11}},maxRotation:45}}, grid:{{display:false}} }}
      }}
    }}
  }});
}}

// ===== Tab 4: 各阶段缺陷分布 =====
const phaseMap = {{'V0.1':'EVT','V1.0':'EVT','TR1':'EVT','TR2':'EVT','V0.2':'DVT','V0.3':'DVT','V0.4':'DVT','TR3':'DVT','DVT':'DVT','V0.5':'PVT','V0.6':'PVT','TR4':'PVT','PVT':'PVT'}};
const phaseOrder = ['EVT','DVT','PVT','LMT'];
const phaseLabels = {{'EVT':'EVT阶段','DVT':'DVT阶段','PVT':'PVT阶段','LMT':'LMT阶段'}};

function renderRoundChart() {{
  const ctx = document.getElementById('roundChart').getContext('2d');
  const filtered = DATA.ALL_DETAILS.filter(d => d.status !== '测试审核不通过关闭' && d.status !== '已取消').filter(d => modelOK(d)).filter(d => phaseOK(d));

  // === 轮次识别（统一规范：TR 节点 / 阶段关键词 / V 版本号；无法识别的归入"其他"）===
  function classifyRound(raw) {{
    const rr = (raw || '').trim();
    if (!rr || rr === '-' || rr === '/' || rr === '无') return '其他';
    // TR 节点（TR0~TR4），兼容误写 VTR1 / TR 1
    const mt = rr.match(/^(?:V)?TR[ _-]?(\d)$/i);
    if (mt) return 'TR' + mt[1];
    // 阶段关键词
    const up = rr.toUpperCase();
    if (['EVT', 'DVT', 'PVT', 'LMT'].indexOf(up) >= 0) return up;
    // 版本号：去 HV/SV/RV/DVT 前缀（仅合并同义写法，不做白名单过滤）
    const m = rr.match(/(?:HV|SV|RV|DVT)?[ _-]*(V?\d+\.\d+)/i);
    if (m) {{
      let v = m[1].startsWith('V') ? m[1] : 'V' + m[1];
      const mm = v.match(/^V(\d+)\.(\d+)$/);
      if (mm) v = 'V' + parseInt(mm[1], 10) + '.' + parseInt(mm[2], 10);
      return v;
    }}
    // 其余一律如实保留（实际数据全部展示，不隐藏）
    return rr;
  }}

  const roundSev = {{}};
  const otherSev = {{严重:0,一般:0,优化建议:0}};
  filtered.forEach(function(d) {{
    const label = classifyRound(d.rawRound);
    let bucket;
    if (label === '其他') bucket = otherSev;
    else bucket = roundSev[label] || (roundSev[label] = {{严重:0,一般:0,优化建议:0}});
    const sev = d.severity||'';
    if(sev.includes('致命')||sev.includes('严重')) bucket['严重']++;
    else if(sev.includes('建议')) bucket['优化建议']++;
    else bucket['一般']++;
  }});
  const otherCount = otherSev['严重'] + otherSev['一般'] + otherSev['优化建议'];
  // —— 轮次排序 key：V 版本按数值升序，TR 节点插入固定时序位置 ——
  //    V0.1=10, TR1=13, TR2=15, V0.2=20, V0.3=30, V0.4=40, TR3=43,
  //    V0.5=50, V0.6=60, TR4=63, V0.7=70, V0.8=80, V0.9=90, V1.0=100 …
  function roundKey(label) {{
    if (!label || label === '其他') return 99999;
    if (label === 'TR1') return 13;
    if (label === 'TR2') return 15;
    if (label === 'TR3') return 43;
    if (label === 'TR4') return 63;
    if (label === 'EVT') return 5;    // 阶段标记：归入 EVT
    if (label === 'DVT') return 35;   // → DVT
    if (label === 'PVT') return 55;   // → PVT
    if (label === 'LMT') return 80;   // → LMT
    const mm = String(label).match(/^V(\d+)\.(\d+)/);
    if (mm) return parseInt(mm[1], 10) * 1000 + parseInt(mm[2], 10) * 10;
    return 90000;   // 无法解析的其他实际值：紧随正常轮次之后显示
  }}
  // —— 阶段归属：以 TR 节点为界 ——
  function roundPhaseOf(label) {{
    const k = roundKey(label);
    if (k <= 15) return 'EVT阶段';   // 至 TR2（含）
    if (k <= 43) return 'DVT阶段';   // TR2 之后 ~ TR3（含）
    if (k <= 63) return 'PVT阶段';   // TR3 之后 ~ TR4（含）
    return 'LMT阶段';                // TR4 之后 + 其他
  }}

  const hasOther = otherCount > 0;

  // x轴标签：全部实际存在的轮次（按数值时序排序），无轮次标记的归入"其他"
  const xLabels = Object.keys(roundSev).sort(function(a, b) {{
    const ka = roundKey(a), kb = roundKey(b);
    if (ka !== kb) return ka - kb;
    return String(a).localeCompare(String(b));
  }});

  // 超长标签截断显示（鼠标悬停/图表 tooltip 仍显示完整值）
  const _MAX_LABEL_CHARS = 8;
  const xLabelsShown = xLabels.map(function(lb) {{
    const s = String(lb);
    return s.length > _MAX_LABEL_CHARS ? (s.slice(0, _MAX_LABEL_CHARS - 1) + '…') : s;
  }});

  // === 自适应留白：按最长（显示）标签估算旋转后的垂直高度，避免与阶段括线重叠 ===
  const _ROT_DEG = 60;
  const _rotRad = _ROT_DEG * Math.PI / 180;
  let _maxLabelW = 0;
  try {{
    const _mc = document.createElement('canvas').getContext('2d');
    _mc.font = '9px system-ui, -apple-system, "Microsoft YaHei", sans-serif';
    xLabelsShown.forEach(function(lb) {{
      const w = _mc.measureText(String(lb)).width;
      if (w > _maxLabelW) _maxLabelW = w;
    }});
  }} catch (e) {{ _maxLabelW = 44; }}
  const _labelRotH = Math.ceil(_maxLabelW * Math.sin(_rotRad)) + 10;   // 标签旋转后占用的高度
  const _bracketOffset = _labelRotH + 16;                              // 括线起画位置（标签下方留 16px）
  const _bottomPad = _bracketOffset + 32;                              // 括线高度28 + 余量
  if (hasOther) xLabels.push('其他');

  const severeVals = xLabels.map(r => r==='其他' ? otherSev['严重'] : (roundSev[r]||{{}}).严重||0);
  const normalVals = xLabels.map(r => r==='其他' ? otherSev['一般'] : (roundSev[r]||{{}}).一般||0);
  const suggestVals = xLabels.map(r => r==='其他' ? otherSev['优化建议'] : (roundSev[r]||{{}}).优化建议||0);

  // === 阶段分组括线（以 TR 节点为界，按实际出现的轮次连续分组）===
  const PHASE_COLORS = {{'EVT阶段':'#E53935','DVT阶段':'#1565C0','PVT阶段':'#2E7D32','LMT阶段':'#8E24AA'}};
  const phaseDefs = [
    {{ phase:'EVT阶段', color:'#E53935' }},
    {{ phase:'DVT阶段', color:'#1565C0' }},
    {{ phase:'PVT阶段', color:'#2E7D32' }},
    {{ phase:'LMT阶段', color:'#8E24AA' }},
  ];
  const bracketRanges = [];
  xLabels.forEach(function(lb, i) {{
    const ph = (lb === '其他') ? 'LMT阶段' : roundPhaseOf(lb);
    const last = bracketRanges[bracketRanges.length - 1];
    if (last && last.phase === ph) {{ last.end = i; }}
    else {{ bracketRanges.push({{ phase: ph, color: PHASE_COLORS[ph], start: i, end: i }}); }}
  }});

  // === 自定义插件：阶段包围框 ===
  const bracketPlugin = {{
    id:'phaseBrackets',
    afterDraw(chart) {{
      try {{
      const {{ ctx, scales, chartArea }} = chart;
      const xScale = scales.x;
      if(!xScale || bracketRanges.length===0) return;
      const barW = xScale.width / xLabels.length;
      const bracketTop = chartArea.bottom + _bracketOffset;
      const bracketH = 28;  // 包围框高度
      ctx.save();
      bracketRanges.forEach((br, i) => {{
        const x0 = xScale.getPixelForValue(xLabels[br.start]) - barW/2;
        const x1 = xScale.getPixelForValue(xLabels[br.end]) + barW/2;
        // 半透明背景
        ctx.fillStyle = br.color + '15';
        ctx.fillRect(x0, bracketTop, x1-x0, bracketH);
        // 顶部粗色条
        ctx.fillStyle = br.color;
        ctx.fillRect(x0, bracketTop, x1-x0, 4);
        // 左、右、底边框
        ctx.strokeStyle = br.color;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(x0, bracketTop, x1-x0, bracketH);
        // 标签文字
        ctx.fillStyle = br.color;
        ctx.font = 'bold 13px system-ui';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(br.phase, (x0+x1)/2, bracketTop + bracketH/2 + 2);
      }});
      ctx.restore();
      }} catch(e) {{ /* bracket draw error, ignore */ }}
    }}
  }};

  if(roundChart) roundChart.destroy();
  roundChart = new Chart(ctx, {{
    type:'bar', data:{{
      labels: xLabelsShown,
      datasets:[
        {{ label:'严重', data:severeVals, backgroundColor:'#D32F2F', borderRadius:0, stack:'s', barPercentage:0.5, categoryPercentage:0.7 }},
        {{ label:'一般', data:normalVals, backgroundColor:'#1976D2', borderRadius:0, stack:'s', barPercentage:0.5, categoryPercentage:0.7 }},
        {{ label:'优化建议', data:suggestVals, backgroundColor:'#388E3C', borderRadius:4, stack:'s', barPercentage:0.5, categoryPercentage:0.7 }}
      ]
    }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      interaction:{{mode:'index',intersect:false}},
      plugins:{{
        legend:{{position:'top',labels:{{usePointStyle:true,padding:14,font:{{size:11}}}}}},
        tooltip:{{ backgroundColor:'rgba(0,0,0,.8)', padding:10, cornerRadius:6 }},
        datalabels:{{ anchor:'center',color:'#fff',font:{{weight:'bold',size:10}}, formatter:function(v){{ return v>0?v:''; }} }}
      }},
      scales:{{
        x:{{ stacked:true, ticks:{{font:{{size:9}}, autoSkip:false, maxRotation:60, minRotation:60}}, grid:{{display:false}} }},
        y:{{ stacked:true, beginAtZero:true, ticks:{{stepSize:1,font:{{size:11}}}}, grid:{{color:'rgba(0,0,0,.06)'}}, title:{{display:true,text:'缺陷数量',font:{{size:11}}}} }}
      }},
      layout:{{ padding:{{ bottom:_bottomPad }} }}
    }},
    plugins: [ChartDataLabels, bracketPlugin]
  }});
  // 表格 — 阶段汇总
  document.getElementById('roundTableBody').innerHTML = phaseDefs.map(function(b) {{
    const segs = bracketRanges.filter(function(r) {{ return r.phase === b.phase; }});
    if (!segs.length) return '<tr><td>'+b.phase+'</td><td>0</td><td>0</td><td>0</td><td>0</td></tr>';
    let sev=0, nrm=0, sug=0;
    segs.forEach(function(br) {{
      for(let i=br.start; i<=br.end; i++) {{ sev+=severeVals[i]; nrm+=normalVals[i]; sug+=suggestVals[i]; }}
    }});
    return '<tr><td>'+b.phase+'</td><td>'+(sev+nrm+sug)+'</td><td>'+sev+'</td><td>'+nrm+'</td><td>'+sug+'</td></tr>';
  }}).join('');
}}

// ===== Tab 5 =====
function renderTrChart() {{
  if(DATA.TR_DATA.length===0) return;
  const ctx = document.getElementById('trChart').getContext('2d');
  const filtered = DATA.ALL_DETAILS.filter(d => d.status !== '测试审核不通过关闭' && d.status !== '已取消').filter(d => modelOK(d)).filter(d => phaseOK(d));
  // TR1: 测试轮数归一化后为 TR1 的缺陷数
  const tr1Total = filtered.filter(d => {{ const r = d.round; return r === 'TR1'; }}).length;
  const trPhases = ['TR1','TR2','TR3','TR4','结项'];
  const trDisplay = ['TR1','TR2','TR3','TR4','结项'];
  const trTargets = {{'TR2':80,'TR3':90,'TR4':93,'结项':95}};
  const results = [];
  // 缺陷总览口径（TR3/TR4/结项共用）：全量剔除 测试审核不通过关闭/已取消
  const totalAll = filtered.length;
  const closedAll = filtered.filter(d => d.status==='已关闭'||d.status==='评审关闭'||d.status==='已解决').length;
  const rateAll = totalAll > 0 ? parseFloat((closedAll/totalAll*100).toFixed(1)) : 0;
  const CLOSE_ST = ['已关闭','评审关闭','已解决'];
  trDisplay.forEach(name => {{
    if (name === 'TR1') {{
      results.push({{ node:'TR1', total:tr1Total, closed:0, rate:0, target:0, phases:'TR1(测试轮次)' }});
      return;
    }}
    if (name === 'TR2') {{
      // TR2：按计划解决阶段 TR1~TR2（不扣除 TR1 轮次）
      const includePhases = ['TR1','TR2'];
      const total = filtered.filter(d => includePhases.includes(d.resolvePhase)).length;
      const closed = filtered.filter(d => CLOSE_ST.includes(d.status) && includePhases.includes(d.resolvePhase)).length;
      const rate = total>0 ? parseFloat((closed/total*100).toFixed(1)) : 0;
      results.push({{ node:name, total, closed, rate, target:trTargets[name]||0, phases:'TR1+TR2(计划解决阶段)' }});
      return;
    }}
    // TR3/TR4/结项：与缺陷总览数据保持一致（全量口径）
    results.push({{ node:name, total:totalAll, closed:closedAll, rate:rateAll, target:trTargets[name]||0, phases:'结项' }});
  }});
  const labels = results.map(r => r.node);
  const rates = results.map(r => r.rate);
  const targets = results.map(r => r.target);
  const totals = results.map(r => r.total);
  if(trChart) trChart.destroy();
  trChart = new Chart(ctx, {{
    type:'bar',
    data:{{
      labels,
      datasets:[
        {{ label:'缺陷总数', data:totals, backgroundColor:'rgba(26,35,126,0.3)', borderColor:'rgba(26,35,126,0.6)', borderWidth:1, barPercentage:0.3, categoryPercentage:0.5, borderRadius:4, order:3, yAxisID:'y-count',
           datalabels:{{ anchor:'end', align:'end', offset:2, color:'#1a237e', font:{{weight:'bold',size:11}}, formatter:function(v,ctx){{ return ctx.dataIndex===0 ? v+'个' : (v>0?v:''); }} }} }},
        {{ label:'实际关闭率', data:rates, backgroundColor:rates.map(v => v>=80?'rgba(67,160,71,0.7)':'rgba(229,57,53,0.7)'), barPercentage:0.45, categoryPercentage:0.6, borderRadius:4, order:2, yAxisID:'y-rate' }},
        {{ label:'目标值', data:targets, type:'line', borderColor:'#1a237e', borderWidth:2.5, borderDash:[6,3], pointBackgroundColor:'#1a237e', pointBorderColor:'white', pointBorderWidth:2, pointRadius:6, pointStyle:'circle', fill:false, tension:.15, order:1, yAxisID:'y-rate' }}
      ]
    }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      plugins:{{
        legend:{{ position:'top', labels:{{ font:{{size:12}}, padding:16, usePointStyle:true, filter:function(item){{ return item.text !== '缺陷总数'; }} }} }},
        tooltip:{{ backgroundColor:'rgba(0,0,0,.8)', padding:10, cornerRadius:6, callbacks:{{ label:function(ctx){{ if(ctx.dataset.label==='缺陷总数') return ctx.dataset.label+': '+ctx.parsed.y+'个'; return ctx.dataset.label+': '+ctx.parsed.y+'%'; }} }} }},
        datalabels:{{ display:true, font:{{weight:'bold',size:11}}, color:'#333', anchor:'end', align:'end', offset:2, formatter:function(v,ctx){{ if(ctx.datasetIndex===0) return ''; return v>0?v+'%':''; }} }}
      }},
      scales:{{
        'y-rate':{{ beginAtZero:true, max:105, position:'left', ticks:{{font:{{size:11}},callback:v=>v+'%'}}, grid:{{color:'rgba(0,0,0,.06)'}}, title:{{display:true,text:'关闭率 (%)',font:{{size:11}}}} }},
        'y-count':{{ beginAtZero:true, position:'right', ticks:{{font:{{size:11}}}}, grid:{{display:false}}, title:{{display:true,text:'缺陷数量 (个)',font:{{size:11}}}} }},
        x:{{ ticks:{{font:{{size:12}}}}, grid:{{display:false}} }}
      }}
    }},
    plugins: [ChartDataLabels]
  }});
  document.getElementById('trTableBody').innerHTML = results.map(r =>
    `<tr>
      <td><strong>${{r.node}}</strong></td>
      <td>${{r.phases||r.node}}</td>
      <td>${{r.total}}</td>
      <td>${{r.closed}}</td>
      <td><span style="font-weight:700;color:${{r.target&&r.rate>=r.target?'#43a047':r.target?'#e53935':'#999'}};">${{r.rate}}%</span></td>
      <td>${{r.target||'-'}}%</td>
      <td><span style="display:inline-block;padding:2px 10px;border-radius:10px;font-size:11px;font-weight:600;color:white;background:${{r.rate>=r.target?'#43a047':'#e53935'}};">${{r.rate>=r.target?'✅ 达标':'❌ 未达标'}}</span></td>
      <td style="color:${{r.rate>=r.target?'#43a047':'#999'}};font-size:11px;">${{r.rate>=r.target?'':'差 '+(r.target-r.rate).toFixed(1)+'%'}}</td>
    </tr>`
  ).join('');
}}

// ===== 数据刷新（SSE自动刷新） =====
function handleRefresh() {{
  const btn = document.getElementById('refreshBtn');
  const pwrap = document.getElementById('progressWrap');
  const bar = document.getElementById('progressBar');
  const ptext = document.getElementById('progressText');

  // GitHub Pages 等静态站点无后端服务，引导前往内网
  if (window.location.hostname !== '10.199.183.123' && window.location.hostname !== 'localhost') {{
    document.getElementById('refreshModal').classList.add('show');
    return;
  }}

  btn.disabled = true; btn.textContent = '⏳ 获取中...';
  pwrap.style.width = '160px';
  bar.style.width = '5%';
  ptext.textContent = '正在连接...';
  ptext.style.display = 'block';

  // 创建 EventSource
  const es = new EventSource('/api/refresh');

  es.addEventListener('progress', function(e) {{
    const data = JSON.parse(e.data);
    bar.style.width = data.pct + '%';
    ptext.textContent = data.msg;
  }});

  es.addEventListener('complete', function(e) {{
    const data = JSON.parse(e.data);
    bar.style.width = '100%';
    ptext.textContent = '页面数据已更新（看板文件后台同步约2分钟）';
    try {{
      // 替换 DATA（合并保留历史趋势/负责人走势，服务端实时接口不含这些历史数据）
      DATA = Object.assign({{}}, data.data, {{
        TREND: DATA.TREND || [],
        PERSON_TREND: DATA.PERSON_TREND || {{ dates: [], byModel: {{}}, bySevModel: {{}} }}
      }});
      // 更新数据源显示为获取数据的时间点
      const now = new Date();
      const ts = now.getFullYear() + '/' + String(now.getMonth()+1).padStart(2,'0') + '/' + String(now.getDate()).padStart(2,'0') + ' ' + String(now.getHours()).padStart(2,'0') + ':' + String(now.getMinutes()).padStart(2,'0');
      document.querySelector('.file-info').textContent = '📡 数据来源' + ts;
      init();
    }} catch(ex) {{
      console.error('刷新渲染异常:', ex);
    }}
    btn.textContent = '✅ 刷新成功';
    setTimeout(function() {{
      btn.disabled = false; btn.textContent = '🔄 刷新数据';
      bar.style.width = '0%';
      ptext.style.display = 'none';
      pwrap.style.width = '80px';
    }}, 8000);
    es.close();
  }});

  es.addEventListener('error', function(e) {{
    let msg = '刷新失败';
    try {{ const d = JSON.parse(e.data); if(d.msg) msg = d.msg; }} catch(ex) {{}}
    bar.style.width = '0%';
    ptext.textContent = msg;
    btn.disabled = false; btn.textContent = '❌ 重试';
    setTimeout(function() {{ ptext.style.display = 'none'; }}, 3000);
    es.close();
  }});
}}

function handleFileUpload(event) {{
  const file = event.target.files[0];
  if (!file) return;
  const bar = document.getElementById('progressBar');
  const btn = document.getElementById('refreshBtn');
  bar.style.width = '70%';
  const reader = new FileReader();
  reader.onload = function(e) {{
    try {{
      bar.style.width = '80%';
      const data = new Uint8Array(e.target.result);
      const workbook = XLSX.read(data, {{type:'array'}});
      const sheet = workbook.Sheets[workbook.SheetNames[0]];
      const json = XLSX.utils.sheet_to_json(sheet);
      if (!json || json.length === 0) throw new Error('表格为空');
      bar.style.width = '90%';
      // 重建数据
      rebuildFromRaw(json);
      bar.style.width = '100%';
      btn.textContent = '✅ 刷新成功';
      setTimeout(function() {{
        btn.disabled = false; btn.textContent = '🔄 刷新数据';
        bar.style.width = '0%';
      }}, 2000);
    }} catch(err) {{
      console.error(err);
      bar.style.width = '0%';
      btn.disabled = false; btn.textContent = '❌ 失败，重试';
      alert('文件解析失败: ' + err.message);
    }}
  }};
  reader.readAsArrayBuffer(file);
  // 重置 input 以便再次选同一文件
  event.target.value = '';
}}

function rebuildFromRaw(raw) {{
  // 重新构建 ALL_DETAILS
  const newDetails = [];
  for (const row of raw) {{
    const model = String(row['机型'] || '');
    const status = String(row['问题状态'] || '');
    const person = String(row['流程未执行人'] || '');
    const resolvePhase = String(row['计划解决阶段'] || '');
    const roundRaw = String(row['测试轮数'] || '');
    let project = String(row['所属项目'] || '');
    if (!project || project === 'nan') project = '未指定';
    newDetails.push({{
      id: String(row['问题编号'] || ''),
      name: String(row['问题名称'] || '').substring(0,80),
      person: person,
      model: model,
      project: project,
      status: status,
      severity: String(row['严重程度'] || ''),
      group: matchGroup(person),
      round: normalizeRound(roundRaw),
      rawRound: roundRaw,
      resolvePhase: resolvePhase,
    }});
  }}
  // 更新全局数据
  DATA.ALL_DETAILS = newDetails;
  DATA.MODELS = [...new Set(newDetails.map(d => d.model).filter(Boolean))].sort();
  // 重建所属项目列表与项目-机型映射
  const projCounter = {{}};
  const projModels = {{}};
  newDetails.forEach(d => {{
    const p = d.project || '未指定';
    projCounter[p] = (projCounter[p] || 0) + 1;
    if (!projModels[p]) projModels[p] = [];
    if (d.model && !projModels[p].includes(d.model)) projModels[p].push(d.model);
  }});
  DATA.PROJECTS = Object.keys(projCounter).sort((a, b) => (projCounter[b] - projCounter[a]) || (a === '未指定' ? 1 : b === '未指定' ? -1 : 0));
  DATA.PROJECT_MODELS = projModels;
  // 更新机型下拉
  selModels = [...DATA.MODELS];
  document.getElementById('modelMenu').innerHTML = '';
  document.querySelector('.model-tags').innerHTML = '';
  initModelMenu();
  // 更新项目下拉
  selProjects = [];
  document.getElementById('projectMenu').innerHTML = '';
  document.querySelector('#projectTags').innerHTML = '';
  initProjectMenu();
  // 重新渲染所有图表
  refreshAll();
}}

function matchGroup(personStr) {{
  for (const g of DATA.GROUPS) {{
    for (const m of g.members) {{
      if (personStr.includes(m)) return g.name;
    }}
  }}
  return '未分配';
}}

function normalizeRound(val) {{
  if (!val || ['','-','/','无','V',' '].includes(val.trim())) return null;
  const s = val.trim();
  let m = s.match(/(?:HV|SV|RV|DVT)?[ -]*(V[0-9]+[.][0-9]+)/i);
  if (m) return m[1].startsWith('V') ? m[1] : 'V' + m[1];
  m = s.match(/V?([0-9]+[.][0-9]+)/);
  if (m) return 'V' + m[1];
  m = s.match(/^TR([0-9]+)$/i);
  if (m) return 'TR' + m[1];
  const phases = ['PVT','EVT','DVT','LMT'];
  for (const p of phases) {{ if (s.toUpperCase().includes(p)) return p; }}
  return null;
}}

// ===== Tab 6 =====
function renderSevere() {{
  const filtered = DATA.ALL_DETAILS.filter(d => d.status !== '测试审核不通过关闭' && d.status !== '已取消').filter(d => modelOK(d)).filter(d => phaseOK(d));
  // A致命/B严重
  const severe = filtered.filter(d => d.severity && (d.severity.includes('A') || d.severity.includes('B')));
  const filterVal = document.getElementById('severeFilter').value;
  let items;
  if (filterVal === 'unfixed') {{
    // 口径与后端一致：已挂起计入未修复
    const unrepairedStatuses = ['开启', '修复中', '已分配', '正在审阅', '测试审核', '已拒绝', '已挂起'];
    items = severe.filter(d => unrepairedStatuses.includes(d.status));
  }} else if (filterVal === 'to_verify') {{
    items = severe.filter(d => d.status === '已修复待验证');
  }} else {{
    items = severe;
  }}
  document.getElementById('severeCount').textContent = `共 ${{items.length}} 条`;
  document.getElementById('severeBody').innerHTML = '';
  items.slice(0, 500).forEach(d => {{
    const sc = d.severity.includes('A')?'tag-sA':'tag-sB';
    const stc = d.status==='已关闭'?'tag-st-closed':['已修复待验证','已解决'].includes(d.status)?'tag-st-fixed':'tag-st-open';
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><small>${{d.id}}</small></td><td><span title="${{d.name.replace(/"/g,'&quot;')}}">${{d.name.length>25?d.name.substring(0,25)+'...':d.name}}</span></td><td><small>${{d.person}}</small></td><td><small>${{d.model}}</small></td><td><span class="tag ${{sc}}">${{d.severity}}</span></td><td><span class="tag ${{stc}}">${{d.status}}</span></td>`;
    document.getElementById('severeBody').appendChild(tr);
  }});
  if (items.length > 500) {{
    const tr = document.createElement('tr');
    tr.innerHTML = `<td colspan="6" style="text-align:center;color:#999;">仅显示前 500 条，共 ${{items.length}} 条</td>`;
    document.getElementById('severeBody').appendChild(tr);
  }}
}}

// ===== 已修复待验证 =====
function renderToVerify() {{
  const g = document.getElementById('toVerifyGroup').value;
  const items = DATA.ALL_DETAILS.filter(d => d.status === '已修复待验证' && d.group === g && modelOK(d));
  document.getElementById('toVerifyCount').textContent = `共 ${{items.length}} 条`;
  document.getElementById('toVerifyBody').innerHTML = items.map(d => `<tr>
    <td>${{d.id}}</td><td style="max-width:300px;white-space:normal;">${{d.name}}</td>
    <td>${{d.person}}</td><td>${{d.model}}</td><td>${{d.severity}}</td><td>${{d.round||'-'}}</td>
  </tr>`).join('');
}}


// ===== TR3 新增严重缺陷（支持 2024/2025/2026 年度筛选） =====
let tr3ProjectChart = null, tr3DomainChart = null, tr3YearChart = null;
let tr3Years = [];   // [] = 全部年份；可多选

function tr3All() {{
  return ((DATA.TR3 || {{}}).items) || [];
}}

function tr3Pick() {{
  const all = tr3All();
  if (!tr3Years.length) return all;
  return all.filter(function (d) {{ return tr3Years.indexOf(String(d.year)) > -1; }});
}}

function tr3ToggleYear(y) {{
  if (!y) {{
    tr3Years = [];
  }} else {{
    const i = tr3Years.indexOf(y);
    if (i > -1) tr3Years.splice(i, 1); else tr3Years.push(y);
  }}
  renderTr3();
}}

function renderTr3YearBar() {{
  const bar = document.getElementById('tr3YearBar');
  if (!bar) return;
  const t = DATA.TR3 || {{}};
  const years = (t.years || []).slice();
  const all = tr3All().length;
  const BTN = 'padding:4px 11px;border-radius:14px;border:1px solid #d5dde8;background:#fff;color:#607d8b;font-size:12px;line-height:1.4;cursor:pointer;';
  const BTN_ON = 'padding:4px 11px;border-radius:14px;border:1px solid #1a237e;background:#1a237e;color:#fff;font-size:12px;line-height:1.4;cursor:pointer;font-weight:600;';
  let html = '<span style="font-size:12px;color:#90a4ae;margin-right:2px;">年度</span>';
  html += '<button data-year="" style="' + (tr3Years.length === 0 ? BTN_ON : BTN) + '">全部 ' + all + '</button>';
  years.forEach(function (x) {{
    const on = tr3Years.indexOf(String(x.year)) > -1;
    html += '<button data-year="' + x.year + '" style="' + (on ? BTN_ON : BTN) + '">' + x.year + ' · ' + x.count + '</button>';
  }});
  bar.innerHTML = html;
  // 事件绑定（避免内联 onclick 的引号冲突）
  bar.querySelectorAll('button[data-year]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{ tr3ToggleYear(btn.getAttribute('data-year') || ''); }});
  }});
}}

function renderTr3() {{
  const t = DATA.TR3 || {{}};
  const items = tr3Pick();
  renderTr3YearBar();

  const closed = items.filter(function (d) {{ return d.status === '已关闭' || d.status === '评审关闭'; }}).length;
  const unknown = items.filter(function (d) {{ return !d.status; }}).length;
  const open = items.length - closed - unknown;
  const projects = new Set(items.map(function (d) {{ return d.project || d.releaseName || ''; }}).filter(Boolean)).size;
  const domains = new Set(items.map(function (d) {{ return d.domain || '未标注'; }})).size;
  const closeRate = items.length ? Math.round(closed / items.length * 100) : 0;
  const scope = tr3Years.length ? (tr3Years.slice().sort().join(' / ') + ' 年') : '全部年份';

  const grid = document.getElementById('tr3KpiGrid');
  if (grid) {{
    grid.innerHTML =
      '<div class="kpi-card kpi-total"><div class="kpi-lbl">TR3后新增严重问题</div><div class="kpi-val">' + items.length + '</div><div class="kpi-sub">' + scope + '</div></div>' +
      '<div class="kpi-card"><div class="kpi-lbl">涉及项目</div><div class="kpi-val" style="color:#1a237e;">' + projects + '</div><div class="kpi-sub">项目维度</div></div>' +
      '<div class="kpi-card kpi-b"><div class="kpi-lbl">涉及责任领域</div><div class="kpi-val">' + domains + '</div><div class="kpi-sub">硬件/软件/结构等</div></div>' +
      '<div class="kpi-card kpi-fixed"><div class="kpi-lbl">已关闭</div><div class="kpi-val">' + closed + '</div><div class="kpi-sub">关闭率 ' + closeRate + '%</div></div>' +
      '<div class="kpi-card kpi-unfixed"><div class="kpi-lbl">未关闭</div><div class="kpi-val">' + open + '</div><div class="kpi-sub">' + (unknown ? ('另有 ' + unknown + ' 条无状态记录') : '待跟踪') + '</div></div>';
  }}

  const info = document.getElementById('tr3SourceInfo');
  if (info) {{
    const src = [];
    if (t.source) src.push(t.source + '（' + (t.updateTime || '-') + '）');
    if (t.historySource) src.push(t.historySource);
    info.textContent = src.length ? ('（来源：' + src.join(' + ') + '）') : '（暂无数据，请先导出 PLM 报表）';
  }}

  // ---- 年度对比（始终显示全部年度，选中项高亮）----
  try {{
    const yrs = t.years || [];
    const yctx = document.getElementById('tr3YearChart');
    if (yctx) {{
      if (tr3YearChart) tr3YearChart.destroy();
      tr3YearChart = new Chart(yctx, {{
        type: 'bar',
        data: {{
          labels: yrs.map(function (x) {{ return x.year + ' 年'; }}),
          datasets: [{{
            label: '新增严重问题',
            data: yrs.map(function (x) {{ return x.count; }}),
            backgroundColor: yrs.map(function (x) {{
              const on = !tr3Years.length || tr3Years.indexOf(String(x.year)) > -1;
              return on ? '#1a237e' : '#b0bec5';
            }}),
            borderRadius: 6,
            maxBarThickness: 64
          }}]
        }},
        options: {{
          responsive: true, maintainAspectRatio: false,
          onClick: function (evt, els) {{
            if (!els || !els.length) return;
            const y = yrs[els[0].index].year;
            tr3ToggleYear(String(y));
          }},
          plugins: {{
            legend: {{ display: false }},
            datalabels: {{
              anchor: 'end', align: 'top', color: '#1a237e', font: {{ weight: 'bold', size: 12 }},
              formatter: function (v) {{ return v + ' 条'; }}
            }}
          }},
          scales: {{ y: {{ beginAtZero: true, ticks: {{ precision: 0 }} }} }}
        }},
        plugins: [ChartDataLabels]
      }});
    }}
  }} catch (e) {{ console.warn('TR3 年度对比渲染失败:', e); }}

  // ---- 项目 / 领域（按当前选中年度）----
  const tally = function (key) {{
    const m = {{}};
    items.forEach(function (d) {{
      const k = d[key] || '未标注';
      m[k] = (m[k] || 0) + 1;
    }});
    return Object.keys(m).map(function (k) {{ return {{ name: k, value: m[k] }}; }})
      .sort(function (a, b) {{ return b.value - a.value; }});
  }};

  try {{
    const pdata = tally('project').slice(0, 10);
    const pctx = document.getElementById('tr3ProjectChart');
    if (pctx) {{
      if (tr3ProjectChart) tr3ProjectChart.destroy();
      tr3ProjectChart = new Chart(pctx, {{
        type: 'bar',
        data: {{
          labels: pdata.map(function (x) {{ return x.name; }}),
          datasets: [{{ label: '数量', data: pdata.map(function (x) {{ return x.value; }}), backgroundColor: '#1a237e', borderRadius: 4 }}]
        }},
        options: {{
          responsive: true, maintainAspectRatio: false, indexAxis: 'y',
          plugins: {{ legend: {{ display: false }} }},
          scales: {{ x: {{ beginAtZero: true, ticks: {{ precision: 0 }} }} }}
        }}
      }});
    }}

    const ddata = tally('domain');
    const dctx = document.getElementById('tr3DomainChart');
    if (dctx) {{
      if (tr3DomainChart) tr3DomainChart.destroy();
      tr3DomainChart = new Chart(dctx, {{
        type: 'doughnut',
        data: {{
          labels: ddata.map(function (x) {{ return x.name; }}),
          datasets: [{{
            data: ddata.map(function (x) {{ return x.value; }}),
            backgroundColor: ['#1a237e', '#e53935', '#43a047', '#fb8c00', '#8e24aa', '#00acc1', '#6d4c41'],
            borderWidth: 2,
            borderColor: '#fff'
          }}]
        }},
        options: {{
          responsive: true, maintainAspectRatio: false, layout: {{ padding: 10 }},
          plugins: {{
            legend: {{ position: 'right', labels: {{ boxWidth: 14, font: {{ size: 12 }} }} }},
            tooltip: {{ callbacks: {{ label: function (ctx) {{ return ctx.label + '：' + ctx.parsed + ' 条'; }} }} }},
            datalabels: {{
              color: '#fff', font: {{ weight: 'bold', size: 11 }}, textAlign: 'center',
              textStrokeColor: 'rgba(0,0,0,.35)', textStrokeWidth: 3,
              formatter: function (value, ctx) {{
                const arr = ctx.dataset.data;
                const total = arr.reduce(function (a, b) {{ return a + b; }}, 0);
                const pct = total ? Math.round((value / total) * 100) : 0;
                return ctx.chart.data.labels[ctx.dataIndex] + '\\n' + value + '条 ' + pct + '%';
              }},
              display: function (ctx) {{
                const arr = ctx.dataset.data;
                const total = arr.reduce(function (a, b) {{ return a + b; }}, 0);
                if (!total) return false;
                return (arr[ctx.dataIndex] / total) >= 0.05;
              }}
            }}
          }}
        }},
        plugins: [ChartDataLabels]
      }});
    }}
  }} catch (e) {{ console.warn('TR3 图表渲染失败(不影响明细表):', e); }}

  const tb = document.getElementById('tr3TableBody');
  if (tb) {{
    if (!items.length) {{
      tb.innerHTML = '<tr><td colspan="11" style="text-align:center;color:#999;">暂无数据，请先导出 PLM「产品问题(TR3复审)」报表</td></tr>';
    }} else {{
      tb.innerHTML = items.map(function (d) {{
        const st = d.status || '状态未知';
        const owner = (d.owner || d.se || '-');
        return '<tr>' +
          '<td>' + (d.seq || '') + '</td>' +
          '<td><b>' + (d.year || '') + '</b></td>' +
          '<td style="white-space:normal;max-width:170px;">' + (d.project || d.releaseName || '') + '</td>' +
          '<td>' + (d.issueCode || '') + '</td>' +
          '<td style="white-space:normal;min-width:300px;">' + (d.issueName || '') + '</td>' +
          '<td>' + (d.level || '') + '</td>' +
          '<td>' + (d.type || d.tr3Type || '') + '</td>' +
          '<td>' + (d.domain || '') + '</td>' +
          '<td>' + owner + '</td>' +
          '<td>' + (d.date || d.originDate || '') + '</td>' +
          '<td>' + st + '</td>' +
        '</tr>';
      }}).join('');
    }}
  }}
}}

function exportTr3Excel() {{
  const items = tr3Pick();
  if (!items.length) {{ alert('暂无数据'); return; }}
  const rows = items.map(function (d) {{
    return {{
      '年度': d.year, '序号': d.seq, '项目/发布单': d.project || d.releaseName, '问题编码': d.issueCode,
      '问题名称': d.issueName, '问题等级': d.level, '类型': d.type || d.tr3Type, '责任领域': d.domain,
      '模块负责人': d.owner, 'SE代表': d.se, '问题日期': d.date || d.originDate,
      '生命周期状态': d.status, 'TR3备注': d.remark
    }};
  }});
  const ws = XLSX.utils.json_to_sheet(rows);
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, 'TR3新增严重缺陷');
  XLSX.writeFile(wb, 'TR3新增严重缺陷明细' + (tr3Years.length ? ('_' + tr3Years.slice().sort().join('')) : '') + '.xlsx');
}}
function refreshAll() {{ initPhaseOptions(); updateGroupSelect(); updateScopeSummary(); renderOverview(); renderTrend(); renderRoundChart(); renderGroupChart(); renderGroupList(); renderTrChart(); renderPersonTrend(); renderTr3(); }}

document.addEventListener('DOMContentLoaded', init);
</script>

<!-- 非内网环境下点击刷新的引导弹窗 -->
<div class="refresh-modal-mask" id="refreshModal">
  <div class="refresh-modal">
    <h3>🔒 刷新功能仅限内网使用</h3>
    <p>GitHub Pages 是静态页面，无法连接 PLM 获取实时数据。<br>请前往内网看板使用刷新功能：<br><b style="color:#1a237e;">http://10.199.183.123:8080</b></p>
    <div class="rm-actions">
      <a class="rm-btn rm-btn-primary" href="http://10.199.183.123:8080" target="_blank">前往内网看板 →</a>
      <button class="rm-btn rm-btn-ghost" onclick="closeRefreshModal()">知道了</button>
    </div>
  </div>
</div>
</body>
</html>'''


# ==================== 主流程 ====================
import time
import subprocess
import sys

TIMEOUT_SEC = 180  # 子进程超时时间（全机型负责人走势 + 15天趋势数据需要更长时间）

def run_as_child():
    """在子进程中执行实际工作 — 通过进程级强杀保证超时可靠"""
    _log_reset()
    t_start = time.time()

    def _step(msg):
        _log(f'[STEP] {msg} (耗时 {time.time()-t_start:.1f}s)')

    # === 预同步：从远程目录复制数据到本地工作区 ===
    _step('同步数据...')
    sync_data()

    _step('加载最新文件...')
    latest_file = load_latest_file()
    if not latest_file:
        _log('[ERROR] 未找到最新报表文件，终止')
        return

    _step('解析Excel...')
    df = load_file(latest_file)
    _log(f'[INFO] 全部数据: {len(df)} 行')

    _step('计算总览...')
    overview = calc_overview(df)

    _step('构建全部明细...')
    all_details = build_details_list(df)

    _step('Skill A筛选...')
    df_skill_a = df[df['机型'].isin(TARGET_MODELS)]
    df_skill_a = df_skill_a[~df_skill_a['问题状态'].isin(EXCLUDE_STATUS)]
    _log(f'[INFO] Skill A筛选后: {len(df_skill_a)} 行')

    _step('计算各组统计...')
    group_stats = calc_group_stats(df_skill_a)
    _log(f'[INFO] 组统计: {len(group_stats)} 组')

    _step('构建Skill A明细...')
    skill_a_details = build_details_list(df_skill_a)
    _log(f'[INFO] Skill A详情: {len(skill_a_details)} 条')

    models = sorted(df['机型'].unique().tolist())

    _step('收集趋势数据...')
    trend = collect_trend_data()
    _log(f'[INFO] 趋势数据: {len(trend)} 个时间点')

    _step('计算阶段分布...')
    round_data = calc_phase_stats(df)

    _step('计算TR节点关闭率...')
    tr_data = calc_tr_closure(df)
    for t in tr_data:
        _log(f'  {t["node"]}: {t["rate"]}% (目标 {t["target"]}%)')

    _step('收集负责人走势数据...')
    person_trend = collect_person_trend()
    _log(f'[INFO] 负责人走势: {len(person_trend["dates"])} 个日期')

    _step('收集TR3新增严重缺陷数据...')
    tr3_data = collect_tr3_data()

    _step('生成HTML...')
    html = generate_html(overview, group_stats, all_details, skill_a_details, models, trend, round_data, tr_data, person_trend, os.path.basename(latest_file), tr3_data=tr3_data)

    _step('写入文件...')
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    fname = f'UN10_缺陷看板_三栏_{timestamp}.html'

    # 1) 先写到本地工作区
    local_html = os.path.join(DEFECT_DIR, fname)
    with open(local_html, 'w', encoding='utf-8') as f:
        f.write(html)

    # 2) 复制到远程目录（沙箱外部）
    remote_html = os.path.join(REMOTE_DIR, fname)
    try:
        shutil.copy2(local_html, remote_html)
        _log(f'[OK] 已同步到远程: {remote_html}')
    except Exception as e:
        _log(f'[WARN] 远程同步失败: {e}')

    # 3) 复制到内网站点
    web_dir = r'C:/Users/niyujia/plm-dashboard-web'
    try:
        shutil.copy2(local_html, os.path.join(web_dir, 'index.html'))
        _log(f'[OK] 已同步到内网站点: {web_dir}/index.html')
    except Exception as e:
        _log(f'[WARN] 内网同步失败: {e}')

    _step('全部完成!')

    # 子进程成功标记
    with open(os.path.join(os.path.dirname(LOG_FILE), '_child_done.txt'), 'w') as f:
        f.write(remote_html)


def main():
    """主入口 — 启动子进程 + 超时保护"""
    _log_reset()

    # 子进程调用标记
    if '--child' in sys.argv:
        run_as_child()
        return

    _log(f'[INFO] 启动子进程，超时={TIMEOUT_SEC}s')
    python_exe = sys.executable
    script = os.path.abspath(__file__)

    try:
        proc = subprocess.Popen(
            [python_exe, '-u', script, '--child'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc.wait(timeout=TIMEOUT_SEC)
        _log(f'[INFO] 子进程正常结束，exitcode={proc.returncode}')

        # 读子进程输出路径
        done_file = os.path.join(os.path.dirname(LOG_FILE), '_child_done.txt')
        if os.path.exists(done_file):
            with open(done_file, 'r') as f:
                output_path = f.read().strip()
            os.remove(done_file)
            return output_path
        else:
            _log('[FAIL] 子进程结束但未生成输出文件')
            return None

    except subprocess.TimeoutExpired:
        _log(f'[TIMEOUT] 子进程超过 {TIMEOUT_SEC}s，强制终止')
        proc.kill()
        proc.wait()
        return None
    except Exception as e:
        _log(f'[ERROR] 主进程异常: {e}')
        return None


if __name__ == '__main__':
    main()