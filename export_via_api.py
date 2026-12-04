# -*- coding: utf-8 -*-
"""
PLM 缺陷报表 API 全量导出（**全字段版**）

为什么需要它：
  - jmreport 页面导出在数据量 > 10000 时必挂（深分页 OFFSET>=10000 服务端 I/O 错误），
    即使成功也只能落 10000 行 → 行不全；
  - 早期 API 版只映射了 11 个字段 → 列不全（丢发现阶段/缺陷类型/提出人/原因分析等）。

本脚本走 jmreport/show 单页大 limit 取全量，并按**页面导出同名列**输出 25 列。

用法：
  python export_via_api.py            # 导出到 F:\\UN10\\PVT\\缺陷
  python export_via_api.py --check    # 只打印 PLM 当前总数，不导出
"""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pandas as pd  # noqa: E402

from server import get_token, plm_post, DEFECT_REPORT_ID  # noqa: E402

DEFECT_DIR = r'F:\UN10\PVT\缺陷'
MIN_ROWS = 500

# API 字段 -> 页面导出同名列（顺序即输出列顺序）
COLS = [
    ('issuenumber', '问题编号'),
    ('issuename', '问题名称'),
    ('createtime', '创建时间'),
    ('lifecyclestate', '问题状态'),
    ('activityname', '流程当前节点'),
    ('combinename', '流程未执行人'),
    ('developowner', '开发负责人'),
    ('missedvalue', '是否漏测'),
    ('severityvalue', '严重程度'),
    ('deftypevalue', '缺陷类型'),
    ('frequencyvalue', '出现频率'),
    ('reqmodulevalue', '需求模块归属'),
    ('casenovalue', '用例编号'),
    ('projtypevalue', '项目类型'),
    ('pjname', '所属项目'),
    ('testfrequencyvalue', '测试轮数'),
    ('modelvalue', '机型'),
    ('solphasevalue', '计划解决阶段'),
    ('discoveryphasevalue', '发现阶段'),
    ('updatetime', '修改时间'),
    ('fullname', '提出人'),
    ('verfailcount', '修复验证不通过次数'),
    ('issueresonvalue', '原因分析'),
    ('devadvicevalue', '开发处理意见或措施'),
    ('selfverifyresultvalue', '缺陷自验证结果'),
]


def fetch_all(token):
    """单页大 limit 取全量；返回 (items, total)"""
    resp = plm_post(DEFECT_REPORT_ID, token, page_no=1, page_size=20000)
    resp.raise_for_status()
    table = resp.json()['result']['dataList']['BUG']
    return table.get('list') or [], table.get('count') or 0


def api_total(token):
    """快速取 PLM 当前总条数"""
    resp = plm_post(DEFECT_REPORT_ID, token, page_no=1, page_size=1)
    resp.raise_for_status()
    return resp.json()['result']['dataList']['BUG'].get('count') or 0


def main():
    check_only = '--check' in sys.argv
    token = get_token()
    if not token:
        print('[FAIL] PLM token 无效，请先 nexgo-plm login')
        return 1

    if check_only:
        print(f'[OK] PLM 缺陷报表当前总数: {api_total(token)}')
        return 0

    items, total = fetch_all(token)
    if not items:
        print('[FAIL] API 返回空数据')
        return 1
    if total and len(items) < total:
        print(f'[WARN] 取回 {len(items)} 条 < 总数 {total} 条（分页截断）')

    df = pd.DataFrame([{zh: (it.get(en) if it.get(en) is not None else '') for en, zh in COLS}
                       for it in items])
    # 责任人口径：流程未执行人(combinename) 优先，空则回退开发负责人
    if '流程未执行人' in df.columns and '开发负责人' in df.columns:
        df['流程未执行人'] = df.apply(
            lambda r: r['流程未执行人'] if str(r['流程未执行人']).strip() else r['开发负责人'],
            axis=1)

    if len(df) < MIN_ROWS:
        print(f'[FAIL] 数据过少: {len(df)} 行（阈值 {MIN_ROWS}）')
        return 1

    today = datetime.now().strftime('%Y%m%d')
    seq = 1
    while True:
        dest = os.path.join(DEFECT_DIR, f'产品问题报表-{today}-{seq:02d}.xlsx')
        if not os.path.exists(dest):
            break
        seq += 1

    df.to_excel(dest, index=False)

    # 落盘后自检：行列数是否与 PLM 一致
    back = pd.read_excel(dest)
    stage_cnt = back['发现阶段'].astype(str).str.strip().value_counts().head(4).to_dict() \
        if '发现阶段' in back.columns else {}
    print(f'[OK] API 全量导出: {os.path.basename(dest)}（{len(back)} 行 / {len(back.columns)} 列，PLM 总数 {total}）')
    print(f'     列: {", ".join(back.columns)}')
    if stage_cnt:
        print(f'     发现阶段: {stage_cnt}')
    if total and len(back) < total:
        print('[WARN] 行数少于 PLM 总数，请检查 API 分页')
    return 0


if __name__ == '__main__':
    sys.exit(main())