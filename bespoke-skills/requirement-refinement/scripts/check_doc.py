#!/usr/bin/env python3
'''需求文档（阶段 1-1）机械自检：拿生成的文档对照模板逐项比对。

骨架与固定文本的期望值直接从模板文件读取，模板改版后自动跟随；
表内语义（编号连续、状态取值、§2.2 与 §3.2 映射等）按小节编号识别。

用法:
  python3 check_doc.py <需求文档.md> [--template <模板.md>] [--raw <文件>|-] [--require-effective]

  --raw                原始需求原文，逐行比对 §1 是否录全、录对；`-` 表示从标准输入读
  --require-effective  额外要求文档已生效（状态为「人工确认通过」，且 §2.5、§3.2、§6 均已签署）

退出码:
  0 通过    1 有不合格项    2 用法或路径错误    3 模板结构与本检查器对不上，检查器需要更新

宿主依赖: python3（3.8 及以上，仅标准库）
'''
import argparse
import re
import sys
from collections import Counter
from pathlib import Path

TEMPLATE_NAME = '阶段1-1-调研-需求文档（需闭环）.md'
DEFAULT_TEMPLATE = Path(__file__).resolve().parents[3] / 'templates' / TEMPLATE_NAME

DRAFT_STATUSES = ('拆解待确认', '调研进行中')
FINAL_STATUSES = ('经调研确定待确认', '人工确认通过')
TYPES = ('功能', '性能', '兼有')
CLOSURES = ('已落实', '已调整', '已否决', '暂不实现', '待确认', '既有已覆盖')
RESULTS = ('维持原拆解', '调整', '已否决', '暂不实现', '待确认', '既有已覆盖')
# §2.2 闭环状态 → §3.2 确定结果：已落实↔维持原拆解、已调整↔调整，其余同名
CLOSURE_TO_RESULT = dict(zip(CLOSURES, RESULTS))
CARRIERS = ('A', 'B', 'C')
FORMS = ('界面输入', '界面呈现', '后台收发')
NONE_BREAKDOWN = '无（未做拆解'
# 仍留在文档里就说明没填的槽位标记
SLOT_MARKERS = ('【待填', '【人工填写', '【拆解摘要', '【确定摘要')
NEEDED = ('需求概要', '修订记录', '1', '2', '2.1', '2.2', '2.3', '2.4', '2.5', '3', '3.1', '3.2',
          '3.3', '3.4', '4', '4.1', '4.2', '4.3', '4.4', '5', '6', '完成前自检')

HEADING_RE = re.compile(r'^(#{1,6})\s+(.*?)\s*$')
NUMBER_RE = re.compile(r'^(\d+(?:\.\d+)*)\.?\s+\S')
SEP_RE = re.compile(r'^:?-+:?$')
R_RE = re.compile(r'^R-(\d{2})$')
P_RE = re.compile(r'^P-(\d{2})$')
# 前后不接字母数字，避免把 R-012、XR-01 这类误当诉求编号
R_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9-])R-(\d{2})(?!\d)')
P_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9-])P-(\d{2})(?!\d)')
DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}')
# 「1-2 §4.3」这类对下游文档章节号的引用
DOWNSTREAM_RE = re.compile(r'(?:1-2|2-1|2-2|2-3|3-1)\s*§')


def is_quote(line):
    return line.lstrip().startswith('>')


def is_table_row(line):
    return line.lstrip().startswith('|')


def is_fence(line):
    s = line.lstrip()
    return s.startswith('```') or s.startswith('~~~')


def is_slot(text):
    return any(marker in text for marker in SLOT_MARKERS)


def is_separator(cells):
    return bool(cells) and all(SEP_RE.match(c) for c in cells if c)


def split_row(line):
    '''按 | 切单元格；反斜杠转义的 | 和反引号里的 | 不算分隔符。'''
    cells, buf, in_code, escaped = [], [], False, False
    for ch in line.strip():
        if escaped:
            buf.append(ch if ch == '|' else '\\' + ch)
            escaped = False
        elif ch == '\\':
            escaped = True
        elif ch == '`':
            in_code = not in_code
            buf.append(ch)
        elif ch == '|' and not in_code:
            cells.append(''.join(buf))
            buf = []
        else:
            buf.append(ch)
    cells.append(''.join(buf))
    if cells and not cells[0].strip():
        cells = cells[1:]
    if cells and not cells[-1].strip():
        cells = cells[:-1]
    return [c.strip() for c in cells]


def heading_number(title):
    m = NUMBER_RE.match(title)
    return m.group(1) if m else None


class Section:
    def __init__(self, level, title, key, start, own_end, end):
        self.level, self.title, self.key = level, title, key
        self.start, self.own_end, self.end = start, own_end, end


class Table:
    def __init__(self, header, rows, start):
        self.header, self.rows, self.start = header, rows, start


class Text:
    '''一份 markdown：按标题切成小节，并记住哪些行在代码块里。'''

    def __init__(self, text):
        self.lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
        self.fence, inside = [], False
        for line in self.lines:
            if is_fence(line):
                inside = not inside
            self.fence.append(inside)
        self.headings = []
        for i, line in enumerate(self.lines):
            if not self.fence[i]:
                m = HEADING_RE.match(line)
                if m:
                    self.headings.append((i, len(m.group(1)), m.group(2)))
        self.sections = []
        for k, (idx, level, title) in enumerate(self.headings):
            # own：到下一个任意级别的标题为止（本节直属内容）；end：到下一个不更深的标题为止（含子节）
            own_end = self.headings[k + 1][0] if k + 1 < len(self.headings) else len(self.lines)
            end = next((h[0] for h in self.headings[k + 1:] if h[1] <= level), len(self.lines))
            number = heading_number(title)
            self.sections.append(Section(level, title, number or title, idx, own_end, end))
        self._by_key = {}
        for sec in self.sections:
            self._by_key.setdefault(sec.key, []).append(sec)

    def sec(self, key):
        '''按编号（'2.2'）或标题（'需求概要'）取小节；缺失或重复时返回 None。'''
        found = self._by_key.get(key, [])
        return found[0] if len(found) == 1 else None

    def content(self, sec, whole=False):
        '''(行号, 文本)：不含标题行、填写块（引用行）、代码块、空行。whole=True 含子节。'''
        end = sec.end if whole else sec.own_end
        return [(i + 1, self.lines[i]) for i in range(sec.start + 1, end)
                if self.lines[i].strip() and not self.fence[i] and not is_quote(self.lines[i])]

    def prose(self, sec, whole=False):
        return [(n, line) for n, line in self.content(sec, whole) if not is_table_row(line)]


def tables_in(text, lo, hi):
    '''[lo, hi) 行内的表格；没有表头分隔行的连续表格行也收进来（header=None）。'''
    found, i = [], lo
    while i < hi:
        if not is_table_row(text.lines[i]) or text.fence[i]:
            i += 1
            continue
        j = i
        while j < hi and is_table_row(text.lines[j]) and not text.fence[j]:
            j += 1
        rows = [(k + 1, split_row(text.lines[k])) for k in range(i, j)]
        if len(rows) >= 2 and is_separator(rows[1][1]):
            found.append(Table(rows[0][1], rows[2:], i))
        else:
            found.append(Table(None, rows, i))
        i = j
    return found


def find_table(tables, first_cell):
    return next((t for t in tables if t.header and t.header[0] == first_cell), None)


def cell(cells, i):
    return cells[i] if i < len(cells) else ''


def label(sec):
    return '§' + sec.key if sec.key[0].isdigit() else sec.key


def hint(text):
    '''把模板槽位文本转成填写提示：【待填：xxx】→ xxx'''
    return text.strip('【】').replace('待填：', '').replace('待填', '').strip(' ：') or '待填'


def shorten(text, limit=60):
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + '…'


def collapse(text):
    return re.sub(r'\s+', ' ', text).strip()


def title_pattern(tpl_title):
    if '【模块名】' not in tpl_title:
        return None
    return re.compile('^' + re.escape(tpl_title).replace(re.escape('【模块名】'), '(.+?)') + '$')


def read_kv(doc, key):
    sec = doc.sec(key)
    table = find_table(tables_in(doc, sec.start, sec.own_end), '项') if sec else None
    return {cells[0]: (n, cells) for n, cells in table.rows if cells} if table else {}


class Reporter:
    def __init__(self):
        self.items = []

    def fail(self, where, msg, line=None):
        self.items.append((line or 10 ** 6, where, 'FAIL', msg))

    def warn(self, where, msg, line=None):
        self.items.append((line or 10 ** 6, where, 'WARN', msg))

    def count(self, level):
        return sum(1 for item in self.items if item[2] == level)

    def dump(self):
        for line, where, level, msg in sorted(self.items):
            pos = '第 %d 行：' % line if line < 10 ** 6 else ''
            print('[%s] %s %s%s' % (level, where, pos, msg))


class Ctx:
    def __init__(self, tpl, doc, report):
        self.tpl, self.doc, self.report = tpl, doc, report
        self.pattern = None
        self.summary = read_kv(doc, '需求概要')
        self.registry = set()   # 已登记的诉求编号
        self.closure = {}       # §2.2：诉求编号 → 闭环状态
        self.perf = set()       # §2.2 中类型为性能 / 兼有的诉求编号
        self.metrics = set()    # §4.3 已登记的指标编号
        self.breakdown = True   # 是否做了初步拆解
        self.carrier = None     # §2.1 判定的承载情况

    def fail(self, sec, msg, line=None):
        self.report.fail(label(sec) if sec else '?', msg, line)

    def warn(self, sec, msg, line=None):
        self.report.warn(label(sec) if sec else '?', msg, line)

    def tables(self, sec, tpl=False):
        text = self.tpl if tpl else self.doc
        return tables_in(text, sec.start, sec.own_end) if sec else []

    def tpl_slots(self, sec, first_cell):
        '''模板里该表各列的槽位文本；文档中与之相同的单元格视为未填。'''
        table = find_table(self.tables(sec, tpl=True), first_cell) if sec else None
        slots = [set() for _ in (table.header if table else [])]
        for _, cells in (table.rows if table else []):
            for i, c in enumerate(cells):
                if '【' in c and i < len(slots):
                    slots[i].add(c)
        return slots

    def unfilled(self, slots, i, value):
        return is_slot(value) or (i < len(slots) and value in slots[i])


def has_marker(ctx, sec, marker):
    return any(marker in line for _, line in ctx.doc.content(sec))


def report_slots(ctx, sec, how):
    for n, line in ctx.doc.content(sec):
        if is_slot(line):
            ctx.fail(sec, '还有未填的槽位（%s）' % how, n)


def check_prose(ctx, sec, how):
    '''本节的文字内容：槽位行逐行报错，一个字没写时在节首报一次。返回是否已有正文。'''
    prose = ctx.doc.prose(sec)
    hits = [n for n, line in prose if is_slot(line)]
    for n in hits:
        ctx.fail(sec, how, n)
    if not prose:
        ctx.fail(sec, how, sec.start + 1)
    return len(hits) < len(prose)


def own_lines(text, sec):
    return text.lines[sec.start:sec.own_end]


def untick(line):
    '''自检清单打不打勾不算改动。'''
    return re.sub(r'\[[xX]\]', '[ ]', line.rstrip())


def check_structure(ctx):
    '''标题序列、文首固定文本、各节填写块、示例行。返回模块名；标题对不上时返回 None。'''
    tpl, doc = ctx.tpl, ctx.doc
    t_list, d_list = tpl.headings, doc.headings
    for k in range(max(len(t_list), len(d_list))):
        t = t_list[k] if k < len(t_list) else None
        d = d_list[k] if k < len(d_list) else None
        same = bool(t and d) and d[1] == t[1]
        if same:
            same = bool(ctx.pattern.match(d[2])) if k == 0 else d[2] == t[2]
        if same:
            continue
        want = '「%s %s」' % ('#' * t[1], t[2].replace('【模块名】', '<模块名>')) if t else '（模板到此结束）'
        got = '「%s %s」' % ('#' * d[1], shorten(d[2])) if d else '（缺失）'
        ctx.report.fail('全文', '第 %d 个标题与模板不一致：应为 %s，实际 %s' % (k + 1, want, got),
                        d[0] + 1 if d else None)
    if not d_list or not ctx.pattern.match(d_list[0][2]):
        where = ctx.report.fail
        where('文首', '这不是按模板生成的需求文档：首行标题应为「%s」'
              % t_list[0][2].replace('【模块名】', '<模块名>'), 1)
        return None
    if any(line.strip() for line in doc.lines[:d_list[0][0]]):
        ctx.report.fail('文首', '标题之前多了内容，文档必须以标题行开头', 1)
    # 固定文本按（层级, 标题）配对，标题错位时也能逐节报出
    for t_sec in tpl.sections:
        d_sec = next((s for s in doc.sections if s.level == t_sec.level and
                      (ctx.pattern.match(s.title) if t_sec is tpl.sections[0] else s.title == t_sec.title)), None)
        if d_sec is None:
            continue
        t_quotes = Counter(l.rstrip() for l in own_lines(tpl, t_sec) if is_quote(l))
        d_quotes = Counter(l.rstrip() for l in own_lines(doc, d_sec) if is_quote(l))
        for text in (t_quotes - d_quotes):
            ctx.fail(t_sec, '固定文本缺失或被改动，请从模板原样复制回来：' + shorten(text), d_sec.start + 1)
        if t_sec.key == '完成前自检':
            t_all = Counter(untick(l) for l in own_lines(tpl, t_sec) if l.strip())
            d_all = Counter(untick(l) for l in own_lines(doc, d_sec) if l.strip())
            for text in (t_all - d_all):
                ctx.fail(t_sec, '自检清单缺失或被改动，请从模板原样复制回来：' + shorten(text), d_sec.start + 1)
    for i, line in enumerate(doc.lines):
        if doc.fence[i]:
            continue
        if is_table_row(line) and '【示例' in line:
            ctx.report.fail('全文', '【示例】行只是格式示范，要整行删除，不要原地改写', i + 1)
        if '【模块名】' in line:
            ctx.report.fail('全文', '【模块名】占位没有替换成本次模块名', i + 1)
    return ctx.pattern.match(d_list[0][2]).group(1).strip()


def check_names(ctx, module):
    '''标题、文件名、需求概要三处的模块名要一致。'''
    if not module:
        return
    want = '阶段1-1-调研-%s需求文档（需闭环）.md' % module
    name = Path(ctx.path).name
    if name != want:
        ctx.report.fail('文件名', '文件名应为「%s」，实际是「%s」' % (want, name))
    row = ctx.summary.get('模块名')
    if row:
        value = cell(row[1], 1)
        if value and not is_slot(value) and value != module:
            ctx.fail(ctx.doc.sec('需求概要'), '需求概要的「模块名」是「%s」，与标题里的「%s」不一致：模块名全工程统一'
                     % (value, module), row[0])


def check_summary(ctx):
    sec, tpl = ctx.doc.sec('需求概要'), read_kv(ctx.tpl, '需求概要')
    if sec is None:
        return
    slots = ctx.tpl_slots(sec, '项')
    for key in ('模块名', '适用产品', '需求背景/价值', '需求内容', '功能效果'):
        row, t_row = ctx.summary.get(key), tpl.get(key)
        if row is None or t_row is None:
            ctx.fail(sec, '需求概要缺少「%s」行，表头与行名不要改动' % key)
            continue
        if ctx.unfilled(slots, 1, cell(row[1], 1)):
            ctx.fail(sec, '「%s」未填：%s' % (key, hint(cell(t_row[1], 1))), row[0])
    row = ctx.summary.get('开发者')
    if row and is_slot(cell(row[1], 1)):
        ctx.warn(sec, '「开发者」还是待填：这一行由人工填写，交付时提醒用户', row[0])


def read_status(ctx):
    row = ctx.summary.get('状态')
    if row is None:
        return None
    m = re.match(r'\s*(拆解待确认|调研进行中|经调研确定待确认|人工确认通过)', cell(row[1], 1))
    if not m:
        ctx.fail(ctx.doc.sec('需求概要'), '「状态」未填：按当前闸口填 拆解待确认 / 调研进行中 / 经调研确定待确认 之一'
                 '（「人工确认通过」只能由领导填）', row[0])
        return None
    return m.group(1)


def check_revisions(ctx):
    sec = ctx.doc.sec('修订记录')
    table = find_table(ctx.tables(sec), '日期')
    if sec is None or table is None:
        return
    real = [(n, cells) for n, cells in table.rows if cells and not is_slot(cell(cells, 0))]
    if not real:
        ctx.fail(sec, '修订记录没有登记：初稿记一行「日期 | 版本 | 修改内容 | 修改人」', table.start + 3)
    for n, cells in real:
        if is_slot(cell(cells, 3)):
            ctx.warn(sec, '「修改人」还是待填，请补上实际修改人', n)


def check_sources(ctx, raw):
    '''§1 原始需求：逐行填全；给了原文时逐行比对是否一字不改。'''
    sec = ctx.doc.sec('1')
    table = find_table(ctx.tables(sec), '提出人/角色')
    if sec is None or table is None:
        return
    rows = [(n, cells) for n, cells in table.rows if cells]
    slots = ctx.tpl_slots(sec, '提出人/角色')
    if all(ctx.unfilled(slots, i, c) for _, cells in rows for i, c in enumerate(cells)):
        ctx.fail(sec, '还没有录入原始需求：一个来源一行，原文一字不改', table.start + 3)
        return
    for n, cells in rows:
        for i, name in enumerate(table.header):
            if ctx.unfilled(slots, i, cell(cells, i)):
                ctx.fail(sec, '「%s」未填' % name.split('（')[0], n)
    if raw is None:
        return
    haystack = collapse(re.sub(r'<br\s*/?>', '\n', '\n'.join(cell(cells, 3) for _, cells in rows), flags=re.I))
    for no, line in enumerate(raw, 1):
        text = collapse(line)
        if text and text not in haystack:
            ctx.fail(sec, '原始需求第 %d 行疑似被改动或漏录，§1 必须一字不改：%s' % (no, shorten(text)))


def listing(nums):
    return '、'.join('R-%02d' % n for n in nums) or '无'


def has_data(ctx, sec):
    '''本节的表里有没有已填的数据行（表头、分隔行、槽位行不算）。'''
    return any(not is_slot(cell(cells, 0)) for t in ctx.tables(sec) if t.header for _, cells in t.rows)


def check_source(ctx, sec, n, name, src):
    '''来源诉求：R-xx（须已登记）或「开发者补充」。'''
    refs = [int(m) for m in R_TOKEN_RE.findall(src)]
    if not src or re.fullmatch(r'【[^】]*】', src) or (not refs and '开发者补充' not in src):
        ctx.fail(sec, '「%s」的来源诉求未填：填 R-xx 或「开发者补充」' % name, n)
        return
    for ref in refs:
        if ref not in ctx.registry:
            ctx.fail(sec, '「%s」引用了没有登记的诉求编号 R-%02d' % (name, ref), n)


def read_carrier(ctx, key):
    '''读承载情况表：§2.1 返回初判，§3.1 返回经调研确定的结果；判不出唯一结果返回 None。'''
    sec = ctx.doc.sec(key)
    table = find_table(ctx.tables(sec), '承载情况')
    if sec is None or table is None:
        ctx.fail(sec if ctx.doc.sec('2') else None, '找不到承载情况表，表头不要改动', sec.start + 1 if sec else None)
        return None
    slots, draft = ctx.tpl_slots(sec, '承载情况'), key == '2.1'
    hit, claim, keep, yes, ok = [], [], [], [], True
    for n, cells in table.rows:
        letter = cell(cells, 0)[:1]
        if letter not in CARRIERS:
            continue
        if draft:
            value = cell(cells, 1)
            if ctx.unfilled(slots, 1, value):
                ctx.fail(sec, '情况 %s 还没有判定：填「是」或「否」，三者恰好命中一个' % letter, n)
                ok = False
            elif value not in ('是', '否'):
                ctx.fail(sec, '情况 %s 的判定应为「是」或「否」，实际是「%s」' % (letter, value), n)
            elif value == '是':
                hit.append(letter)
        else:
            first, final = cell(cells, 1), cell(cells, 2)
            if ctx.unfilled(slots, 1, first) or ctx.unfilled(slots, 2, final):
                ctx.fail(sec, '情况 %s 没有填全：「§2.1 初步判定」与「经调研确定」两列都要填'
                         '（未做拆解时初步判定写「—（未做拆解）」，经调研确定填「是」或「否」）' % letter, n)
                ok = False
                continue
            m = re.search(r'(?:调整为|确定为)\s*([ABC])', final)
            if m:
                claim.append(m.group(1))
            elif final == '是':
                yes.append(letter)
            elif first == '是' and '维持' in final:
                keep.append(letter)
        basis = cell(cells, 2 if draft else 3)
        if ctx.unfilled(slots, 2 if draft else 3, basis):
            ctx.fail(sec, '情况 %s 的「%s」未填：%s' % (
                letter, '判定依据' if draft else '确定依据', 'R-xx + 一句话理由' if draft else '1-2 实测 / R-xx'), n)
        elif draft and not R_TOKEN_RE.search(basis):
            ctx.fail(sec, '情况 %s 的判定依据没有诉求编号：写成「R-xx + 一句话理由」' % letter, n)
    if not ok:
        return None
    final = hit if draft else (claim or keep or yes)
    if len(final) != 1:
        what = ('承载情况必须恰好命中 A / B / C 之一' if draft else
                '判不出唯一的承载情况：没变化时选中行写「维持」，被推翻时在新选中的行写「调整为 X」')
        ctx.fail(sec, '%s（当前：%s）' % (what, '、'.join(final) or '无'), sec.start + 1)
        return None
    return final[0]


def read_rows(ctx, key):
    '''读诉求表（§2.2 或 §3.2）→ (小节, [(行号, 编号, 单元格)])；槽位行与编号格式错误的行逐行报错。'''
    sec = ctx.doc.sec(key)
    table = find_table(ctx.tables(sec), '诉求编号')
    if sec is None or table is None:
        if sec:
            ctx.fail(sec, '找不到诉求表，表头不要改动', sec.start + 1)
        return sec, []
    rows = []
    for n, cells in table.rows:
        head = cell(cells, 0)
        if '【示例' in head:
            continue  # 示例行由全文检查统一报
        if is_slot(head):
            ctx.fail(sec, '还有未填的槽位行：按实际诉求逐行填写，多余的槽位行删掉', n)
        elif not R_RE.match(head):
            ctx.fail(sec, '诉求编号应为 R-01、R-02 这样的两位编号，实际是「%s」' % (head or '空'), n)
        else:
            rows.append((n, int(head[2:]), cells))
    return sec, rows


def check_numbering(ctx, sec, rows, prefix):
    nums = [num for _, num, _ in rows]
    if len(nums) != len(set(nums)) or set(nums) != set(range(1, len(nums) + 1)):
        miss = sorted(set(range(1, max(nums) + 1)) - set(nums))
        dup = sorted({num for num in nums if nums.count(num) > 1})
        ctx.fail(sec, '%s 编号应自 %s01 起连续、不复用：缺 %s%s' % (
            prefix, prefix, '、'.join('%s-%02d' % (prefix, m) for m in miss) or '无',
            ('；重复 ' + '、'.join('%s-%02d' % (prefix, d) for d in dup)) if dup else ''))
    elif nums != sorted(nums):
        ctx.warn(sec, '%s 编号没有按顺序排列' % prefix)


def check_closure_rows(ctx):
    '''§2.2 诉求逐项拆解。'''
    sec, rows = read_rows(ctx, '2.2')
    if sec is None:
        return
    if not rows:
        ctx.fail(sec, '还没有登记诉求：§1 原文的每一项诉求都要拆成一行 R-xx（自 R-01 起编）')
        return
    check_numbering(ctx, sec, rows, 'R')
    slots = ctx.tpl_slots(sec, '诉求编号')
    for n, num, cells in rows:
        quote, kind, state, dest = (cell(cells, i) for i in range(1, 5))
        if ctx.unfilled(slots, 1, quote):
            ctx.fail(sec, 'R-%02d 的「原文摘录」未填：照抄原文、不改写；开发者补充行写「开发者补充：…」' % num, n)
        if kind not in TYPES:
            ctx.fail(sec, 'R-%02d 的需求类型应为 功能 / 性能 / 兼有，实际是「%s」' % (num, kind or '空'), n)
        if state not in CLOSURES:
            ctx.fail(sec, 'R-%02d 的闭环状态应为六种之一（%s），实际是「%s」' % (num, ' / '.join(CLOSURES), state or '空'), n)
        if ctx.unfilled(slots, 4, dest):
            ctx.fail(sec, 'R-%02d 的「处理结果去向」未填：写明落点（§2.3 / §2.4 / §4.2 / §4.3）或原因与依据' % num, n)
        elif state == '待确认' and not DATE_RE.search(dest):
            ctx.warn(sec, 'R-%02d 是「待确认」，去向里要写明指派给谁、计划哪天闭环' % num, n)
        if kind in ('性能', '兼有'):
            ctx.perf.add(num)
        ctx.registry.add(num)
        ctx.closure[num] = state


# 侧别小节：不承载时的标记 / 需要填写的承载 / 登记表里要填的行 / 参数表名
SIDES = {'2.3': ('无（纯后台承载', ('A', 'B'), ('界面受众', '界面依赖'), '界面参数'),
         '2.4': ('无（纯界面承载', ('A', 'C'), ('落点模块', '后台受众', '后台依赖'), '后台参数'),
         '3.3': ('无（纯后台承载', ('A', 'B'), (), None),
         '3.4': ('无（纯界面承载', ('A', 'C'), (), None)}


def check_none_side(ctx, sec, marker, gate):
    if not has_marker(ctx, sec, marker):
        ctx.fail(sec, '本侧不承载时应写一行「%s，见 %s）」' % (marker, gate), sec.start + 1)
    report_slots(ctx, sec, '写「无」时保留填写块、删掉表格，只留那一行')


def check_params(ctx, sec, name):
    table = find_table(ctx.tables(sec), name)
    if table is None:
        ctx.fail(sec, '找不到「%s」表，表头不要改动' % name, sec.start + 1)
        return
    real = [(n, cells) for n, cells in table.rows if not is_slot(cell(cells, 0))]
    for n, cells in table.rows:
        if is_slot(cell(cells, 0)):
            ctx.fail(sec, '还有未填的槽位行：逐项登记参数，多余的槽位行删掉', n)
    if not real:
        ctx.fail(sec, '本侧承载时至少登记一项参数', table.start + 3)
    for n, cells in real:
        check_source(ctx, sec, n, cell(cells, 0), cell(cells, 1))
        if not cell(cells, 2):
            ctx.fail(sec, '「%s」的说明未填' % cell(cells, 0), n)


def check_side_draft(ctx, key):
    marker, wanted, info_rows, params = SIDES[key]
    sec, carrier = ctx.doc.sec(key), ctx.carrier
    if sec is None or carrier is None:
        return
    if carrier not in wanted:
        check_none_side(ctx, sec, marker, '§2.1')
        return
    if has_marker(ctx, sec, marker):
        ctx.fail(sec, '承载为 %s 时本侧有新增或改动，本节必须填写，不能写「无」' % carrier, sec.start + 1)
    info = find_table(ctx.tables(sec), '项')
    if info is None:
        ctx.fail(sec, '找不到登记表，表头不要改动', sec.start + 1)
    else:
        slots = ctx.tpl_slots(sec, '项')
        for n, cells in info.rows:
            name = cell(cells, 0)
            if name.startswith(info_rows) and ctx.unfilled(slots, 1, cell(cells, 1)):
                ctx.fail(sec, '「%s」未填：%s' % (name.split('（')[0], hint(cell(cells, 1))), n)
    check_params(ctx, sec, params)


def check_gate_25(ctx, status):
    '''§2.5：拆解摘要由 AI 写；确认表由领导签，状态要与签的结论对得上。'''
    sec = ctx.doc.sec('2.5')
    if sec is None:
        return
    how = '拆解摘要未写：不超过 3 句，写承载判定 / 拆成几项 / 例外优先级清单 / 性能诉求的领导预期口径'
    prose = [line for _, line in ctx.doc.prose(sec) if not is_slot(line)]
    if check_prose(ctx, sec, how) and ctx.perf and not any('性能' in line for line in prose):
        ctx.warn(sec, '有性能类诉求（%s），拆解摘要里要有一句性能诉求的领导预期口径' % listing(sorted(ctx.perf)))
    table = find_table(ctx.tables(sec), '确认人（领导，人工填写）')
    n, cells = table.rows[0] if table and table.rows else (None, [])
    verdict = cell(cells, 2).strip()
    signed = verdict.startswith('通过') and not is_slot(verdict)
    if status == '拆解待确认' and signed:
        ctx.fail(sec, '§2.5 已签「通过」，状态应推进为「调研进行中」', n)
    if status != '拆解待确认' and not signed:
        ctx.fail(sec, '做了拆解的文档要等 §2.5 签了「通过」才能进入调研及之后的阶段；当前结论是「%s」'
                 % (verdict or '未填'), n)


PENDING_DEP_RE = re.compile(r'待.{0,8}(确认|调研)')


def check_unconfirmed(ctx, status):
    '''初稿：依赖里有待 1-2 确认的既有模块时，§2.2 应有「待确认」的诉求（模板 §2.4：依赖确认前相关诉求保持「待确认」）。
    依赖和诉求的对应关系文档里没有登记，脚本判不准，只在一条「待确认」都没有时提醒。'''
    if status in FINAL_STATUSES or not ctx.closure:
        return
    pending = [n for key in ('2.3', '2.4') for n in pending_dependencies(ctx, key)]
    if pending and '待确认' not in ctx.closure.values():
        ctx.warn(ctx.doc.sec('2.2'), '§2.3 / §2.4 的依赖里有待 1-2 确认的既有模块（第 %s 行）：依赖确认前相关诉求应保持「待确认」'
                 '并指派到人、给出日期，而 §2.2 现在没有「待确认」行，请核对' % '、'.join(str(n) for n in pending))


def pending_dependencies(ctx, key):
    '''§2.3 / §2.4 登记表里还写着「待…确认 / 调研」的依赖行：[(行号, 文本)]。'''
    sec = ctx.doc.sec(key)
    table = find_table(ctx.tables(sec), '项')
    return [(n, cell(cells, 1)) for n, cells in (table.rows if sec and table else [])
            if '依赖' in cell(cells, 0) and PENDING_DEP_RE.search(cell(cells, 1))]


def check_alignment(ctx, rows):
    '''定稿后 §2 要按 §3 回改（模板 §3：两者不一致时以 §3 为准回改 §2）。'''
    for key, params in (('2.3', '界面参数'), ('2.4', '后台参数')):
        sec = ctx.doc.sec(key)
        for n, _ in (pending_dependencies(ctx, key) if sec else []):
            ctx.warn(sec, '依赖还写着「待确认」：定稿后 §2 要按 §3 回改，把 1-2 的确认结论写进来；'
                     '变化过程留在 §3.3 / §3.4 的「原内容 → 调整后内容」里', n)
        table = find_table(ctx.tables(sec), params)
        for n, cells in (table.rows if sec and table else []):
            refs = [int(m) for m in R_TOKEN_RE.findall(cell(cells, 1))]
            if refs and all(ctx.closure.get(r) in ('已否决', '暂不实现') for r in refs):
                ctx.fail(sec, '「%s」的来源诉求 %s 已否决或暂不实现，§2 里不应再留着它的拆解行（与闭环状态矛盾）'
                         % (cell(cells, 0), listing(refs)), n)
    sec = ctx.doc.sec('3.4')
    table = next((t for t in ctx.tables(sec) if t.header and t.header[0].startswith('变化对象')), None)
    for n, cells in (table.rows if sec and table else []):
        if '不成立' in cell(cells, 2) and not any(cell(c, 3) == '待确认' for _, _, c in rows):
            ctx.warn(sec, '有依赖的确认结论是「不成立」：依赖确认前相关诉求应保持「待确认」并指派到人、给出日期，'
                     '而 §3.2 没有「待确认」行，请核对', n)


def check_breakdown(ctx, status):
    '''§2 初步拆解：做了就逐节核对，没做就核对「无」的写法。'''
    keys = ('2.1', '2.2', '2.3', '2.4')
    if any(ctx.doc.sec(key) is None for key in keys + ('2.5',)):
        return
    secs = [ctx.doc.sec(key) for key in keys]
    ctx.breakdown = not any(has_marker(ctx, sec, NONE_BREAKDOWN) for sec in secs)
    if not ctx.breakdown:
        for sec in secs:
            if not has_marker(ctx, sec, NONE_BREAKDOWN):
                ctx.fail(sec, '未做拆解时本节保留填写块、删掉表格，写一行「无（未做拆解，以 §3 为准）」', sec.start + 1)
            report_slots(ctx, sec, '未做拆解时表格整表删除，只留填写块和那一行')
        sec = ctx.doc.sec('2.5')
        if not has_marker(ctx, sec, NONE_BREAKDOWN):
            ctx.fail(sec, '未做拆解时本节写一行「无（未做拆解，直接调研，以 §3 为准）」', sec.start + 1)
        if status == '拆解待确认':
            ctx.fail(ctx.doc.sec('需求概要'), '未做拆解的文档不经过拆解确认，初始状态应为「调研进行中」')
        return
    ctx.carrier = read_carrier(ctx, '2.1')
    check_closure_rows(ctx)
    check_side_draft(ctx, '2.3')
    check_side_draft(ctx, '2.4')
    check_gate_25(ctx, status)
    check_unconfirmed(ctx, status)


def check_result_rows(ctx):
    '''§3.2 诉求逐项确定 → [(行号, 编号, 单元格)]。'''
    sec, rows = read_rows(ctx, '3.2')
    if sec is None:
        return []
    if not rows:
        ctx.fail(sec, '还没有逐项确定：沿用 §2.2 的编号逐行登记（未做拆解的从 §1 逐条自 R-01 起编），每行都要有确定结果与确定后表述')
        return []
    check_numbering(ctx, sec, rows, 'R')
    nums = sorted(num for _, num, _ in rows)
    if ctx.breakdown and ctx.closure and sorted(ctx.closure) != nums:
        ctx.fail(sec, '诉求编号与 §2.2 不一致：§3.2 沿用 §2.2 的编号（§2.2 有 %s，本节有 %s）'
                 % (listing(sorted(ctx.closure)), listing(nums)))
    if not ctx.breakdown:
        ctx.registry.update(nums)
    slots = ctx.tpl_slots(sec, '诉求编号')
    names = ('诉求编号', '原文/拆解要点', '调研结论 / 不做原因', '确定结果', '确定后表述', '后续安排')
    for n, num, cells in rows:
        for i in range(1, 6):
            if ctx.unfilled(slots, i, cell(cells, i)):
                ctx.fail(sec, 'R-%02d 的「%s」未填' % (num, names[i]), n)
        result = cell(cells, 3)
        if result not in RESULTS:
            ctx.fail(sec, 'R-%02d 的确定结果应为六种之一（%s），实际是「%s」'
                     % (num, ' / '.join(RESULTS), result or '空'), n)
            continue
        if result != '维持原拆解' and cell(cells, 2) in ('', '—', '-'):
            ctx.fail(sec, 'R-%02d 不是「维持原拆解」，必须填「调研结论 / 不做原因」：写一句话结论，实测依据由 1-2 按 R-xx 留痕'
                     % num, n)
        later = cell(cells, 5)
        if result in ('待确认', '暂不实现') and later in ('', '—', '-'):
            ctx.fail(sec, 'R-%02d 是「%s」，「后续安排」未填：%s' % (
                num, result, '指派到具体人并给计划闭环日期' if result == '待确认'
                else '写可判定到期的复评节点（目标版本与日期，或可观测条件）'), n)
        elif result == '待确认' and not DATE_RE.search(later):
            ctx.warn(sec, 'R-%02d 是「待确认」，后续安排里要有计划闭环日期' % num, n)
        if num in ctx.closure and CLOSURE_TO_RESULT[ctx.closure[num]] != result:
            ctx.fail(sec, 'R-%02d 在 §2.2 的闭环状态是「%s」，与这里的「%s」不对应：按映射回改 §2.2'
                     '（维持原拆解↔已落实、调整↔已调整，其余同名）' % (num, ctx.closure[num], result), n)
    return rows


def check_side_final(ctx, key, carrier):
    marker, wanted = SIDES[key][0], SIDES[key][1]
    sec = ctx.doc.sec(key)
    if sec is None or carrier is None:
        return
    if carrier not in wanted:
        check_none_side(ctx, sec, marker, '§3.1')
        return
    if has_marker(ctx, sec, marker):
        ctx.fail(sec, '承载为 %s 时本侧有内容，本节必须登记，不能写「无」' % carrier, sec.start + 1)
    report_slots(ctx, sec, '无变化写「维持 §2.x，无调整」，有变化逐行登记调整后内容并回链 R-xx')
    if not any('维持' in line for _, line in ctx.doc.prose(sec)) and not has_data(ctx, sec):
        ctx.fail(sec, '未登记：经调研无变化写「维持 %s，无调整」，有变化逐行登记调整后内容并回链 R-xx'
                 % ('§2.3' if key == '3.3' else '§2.4'), sec.start + 1)


def check_shape(ctx, carrier):
    '''§4.1 功能定位。'''
    sec = ctx.doc.sec('4.1')
    table = find_table(ctx.tables(sec), '界面元素')
    if sec is None or table is None:
        return
    how = '先写 1~2 个典型使用场景（角色、情境、操作步骤、预期结果），再写 3~5 句功能定位'
    check_prose(ctx, sec, how)
    for n, cells in table.rows:
        if any(is_slot(c) for c in cells):
            ctx.fail(sec, '对应表未填：%s' % ('逐项登记界面元素与后台能力的对应关系' if carrier == 'A'
                                           else '单侧承载时整表写「—（承载见 §3.1）」'), n)
    if carrier == 'A' and not has_data(ctx, sec):
        ctx.fail(sec, '承载 A 时要逐项登记界面元素与后台能力的对应关系', table.start + 3)


def check_fields(ctx):
    '''§4.2 字段登记。'''
    sec = ctx.doc.sec('4.2')
    table = find_table(ctx.tables(sec), '字段标准名')
    if sec is None or table is None:
        return
    rows = []
    for n, cells in table.rows:
        if is_slot(cell(cells, 0)):
            ctx.fail(sec, '还有未填的槽位行：界面输入、界面呈现、后台收发参数逐行登记，多余的槽位行删掉', n)
        else:
            rows.append((n, cells))
    if not rows and not has_marker(ctx, sec, '无（'):
        ctx.fail(sec, '字段登记表为空：界面可输入项、界面呈现项、后台收发参数统一在本表逐行登记', table.start + 3)
    for n, cells in rows:
        name, form, rule = cell(cells, 0), cell(cells, 1), cell(cells, 6)
        if form not in FORMS:
            ctx.fail(sec, '「%s」的承载形态应为 界面输入 / 界面呈现 / 后台收发 三选一，实际是「%s」' % (name, form or '空'), n)
        check_source(ctx, sec, n, name, cell(cells, 2))
        if not cell(cells, 4):
            ctx.fail(sec, '「%s」的取值约束未填' % name, n)
        if cell(cells, 5) not in ('是', '否'):
            ctx.fail(sec, '「%s」的「是否敏感」填 是 或 否（为「是」时界面显示与日志记录均脱敏为 ******）' % name, n)
        if form == '界面呈现':
            if rule not in ('—', '-'):
                ctx.fail(sec, '「%s」是界面呈现行，「校验要求」应写「—」' % name, n)
        elif 'FIELD-' not in rule and '无适用规则' not in rule:
            ctx.fail(sec, '「%s」是%s，「校验要求」必须填 field-constraint.md 的 FIELD 规则编号（如 FIELD-01）；'
                     '确无适用规则写「无适用规则（已核对参数表）」' % (name, form), n)


def check_metrics(ctx):
    '''§4.3 性能需求。'''
    sec = ctx.doc.sec('4.3')
    table = find_table(ctx.tables(sec), '指标编号')
    if sec is None or table is None:
        return
    rows, covered = [], set()
    for n, cells in table.rows:
        head = cell(cells, 0)
        if '【示例' in head:
            continue  # 示例行由全文检查统一报
        if is_slot(head):
            ctx.fail(sec, '§4.3 还没有回填：性能与资源占用指标自 P-01 起逐条登记（§6 前必须完成）', n)
        elif not P_RE.match(head):
            ctx.fail(sec, '指标编号应为 P-01、P-02 这样的两位编号，实际是「%s」' % (head or '空'), n)
        else:
            rows.append((n, int(head[2:]), cells))
    if not rows and not has_marker(ctx, sec, '无（'):
        ctx.fail(sec, '§4.3 未回填：性能与资源占用指标自 P-01 起逐条登记，§6 前必须完成；确无性能类诉求时写明原因',
                 table.start + 3)
    check_numbering(ctx, sec, rows, 'P')
    for n, num, cells in rows:
        target, method, src = cell(cells, 2), cell(cells, 3), cell(cells, 4)
        if not cell(cells, 1):
            ctx.fail(sec, 'P-%02d 的「指标」未填' % num, n)
        if not target:
            ctx.fail(sec, 'P-%02d 的「目标值」未填：给出可验证的数字或时限' % num, n)
        for word in ('尽量', '实时'):
            if word in target:
                ctx.fail(sec, 'P-%02d 的目标值里有「%s」，不可验收：改成可验证的数字或时限'
                         '（「实时」类诉求在 §3.2 调整为可量化表述）' % (num, word), n)
        lost = [m for m in '①②③④' if m not in method]
        if lost:
            ctx.fail(sec, 'P-%02d 的「测量方式/条件」缺要素 %s：用 ①数据规模 ②测量步骤与计时起止点 '
                     '③测量次数与取值口径 ④环境基线 标出四要素' % (num, '、'.join(lost)), n)
        check_source(ctx, sec, n, 'P-%02d' % num, src)
        covered.update(int(m) for m in R_TOKEN_RE.findall(src))
        ctx.metrics.add(num)
    lost = sorted(ctx.perf - covered)
    if ctx.breakdown and lost:
        ctx.fail(sec, '§2.2 中类型为「性能 / 兼有」的 %s 在本表没有对应指标行（「来源诉求」列填该 R-xx）'
                 % listing(lost), table.start + 3)


def check_non_goals(ctx, excluded):
    '''§4.4 边界与非目标：§3.2 里不做类的诉求要逐条出现。'''
    sec = ctx.doc.sec('4.4')
    if sec is None:
        return
    how = '未填：写本期明确不做的内容（没有就写「无」）'
    check_prose(ctx, sec, how)
    text = '\n'.join(line for _, line in ctx.doc.content(sec))
    for num in excluded:
        if not re.search(r'R-0?%d(?!\d)' % num, text):
            ctx.fail(sec, '§3.2 中 R-%02d 是不做类结果，本节要逐条列入（简写「R-xx：一句话，详见 §3.2」）' % num,
                     sec.start + 1)


def check_terms(ctx):
    '''§5 术语与命名登记。'''
    sec = ctx.doc.sec('5')
    table = find_table(ctx.tables(sec), '标准名')
    if sec is None:
        return
    how = '未填：写本文档引入的新概念、新字段在术语表的登记情况，无新增写「无新增」'
    prose = ctx.doc.prose(sec)
    for n, line in prose:
        if is_slot(line):
            ctx.fail(sec, how, n)
    for n, cells in (table.rows if table else []):
        if is_slot(cell(cells, 0)):
            ctx.fail(sec, '还有未填的槽位行：登记了就逐行填全（标准名 | 登记日期 | 含义 | 首次出现章节），'
                         '没新增就删掉这一行并写「无新增」', n)
    if not [line for _, line in prose if not is_slot(line)] and not (table and has_data(ctx, sec)):
        ctx.fail(sec, how, sec.start + 1)


def check_batches(ctx, rows):
    '''批次签只能覆盖连续的「维持原拆解」行，写「批次 x」的行都要被某个批次覆盖到。'''
    sec = ctx.doc.sec('3.2')
    table = find_table(ctx.tables(sec), '批次号')
    results = {num: cell(cells, 3) for _, num, cells in rows}
    cover = []
    for n, cells in (table.rows if table else []):
        name, span = cell(cells, 0), cell(cells, 1)
        if is_slot(name):
            continue
        nums = [int(m) for m in R_TOKEN_RE.findall(span)]
        if not nums:
            ctx.fail(sec, '批次「%s」的「行号范围」没有诉求编号（如 R-02 或 R-02 ~ R-04）' % name, n)
        members = list(range(nums[0], nums[1] + 1)) if len(nums) == 2 else nums
        wrong = [m for m in members if results.get(m) != '维持原拆解']
        if wrong:
            ctx.fail(sec, '批次「%s」只能覆盖连续的「维持原拆解」行，R-%02d 不是' % (name, wrong[0]), n)
        cover.append((name, members))
    for line, num, cells in rows:
        signer = cell(cells, 6).strip()
        m = re.match(r'批次\s*(\S+)', signer)
        if m and not any(m.group(1) in name and num in members for name, members in cover):
            ctx.fail(sec, 'R-%02d 的确认人写的是「%s」，但批次确认区里没有覆盖它的批次' % (num, signer), line)


def check_gate_6(ctx, status, rows):
    '''§6：汇总由 AI 随签字生成；确认表由领导签；状态要与签的结论对得上。'''
    sec = ctx.doc.sec('6')
    if sec is None:
        return
    effective = status == '人工确认通过'
    total = find_table(ctx.tables(sec), '维持原拆解')
    row = next(((n, cells) for n, cells in total.rows if not is_slot(cell(cells, 0))), None) if total else None
    if row is None:
        # 汇总在送签前才生成（模板要求 AI 出稿时 §6 空置），生效之前空着不算错
        if effective:
            ctx.fail(sec, '文档已生效，但「确定结果汇总」缺失', total.start + 3 if total else sec.start + 1)
        elif rows and all(not is_slot(cell(cells, 6)) and cell(cells, 6) for _, _, cells in rows):
            ctx.warn(sec, '§3.2 已逐行确认，送签前要生成「确定结果汇总」（SKILL.md 模式 F）', total.start + 3 if total else None)
    else:
        n, cells = row
        counts = Counter(cell(cells, 3) for _, _, cells in rows)
        for i, name in enumerate(RESULTS):
            value = cell(cells, i)
            if not value.isdigit() or int(value) != counts[name]:
                ctx.fail(sec, '汇总里「%s」填的是「%s」，与 §3.2 逐行统计的 %d 行不一致：'
                         '汇总随签字一并生成，退回后作废重填' % (name, value or '空', counts[name]), n)
        if is_slot(cell(cells, 6)) or not cell(cells, 6):
            ctx.fail(sec, '汇总的「重点拍板 R-xx」未填：列出需要领导重点拍板的诉求编号，没有就写「无」', n)
    table = find_table(ctx.tables(sec), '确认人（领导，人工填写）')
    n, cells = table.rows[0] if table and table.rows else (None, [])
    verdict, signer = cell(cells, 2).strip(), cell(cells, 0).strip()
    signed = verdict.startswith('通过') and not is_slot(verdict)
    if signed and not effective:
        ctx.fail(sec, '§6 已填「通过」，但需求概要的状态还是「%s」：状态与 §6 必须一致（「人工确认通过」由领导改）'
                 % status, n)
    if effective:
        if not signed:
            ctx.fail(sec, '状态是「人工确认通过」，但 §6 的结论不是「通过」', n)
        if not signer or is_slot(signer):
            ctx.fail(sec, '状态是「人工确认通过」，但 §6 的确认人未填', n)
        for line, num, cells in rows:
            if is_slot(cell(cells, 6)) or not cell(cells, 6) or is_slot(cell(cells, 7)):
                ctx.fail(sec, '状态是「人工确认通过」，但 R-%02d 还没有领导确认（确认人、确认日期由领导填写）' % num, line)
        check_batches(ctx, rows)


def check_final(ctx, status):
    '''§3–§6：经调研确定、运行形态、术语登记、人工确认前的准备。'''
    sec = ctx.doc.sec('3')
    if sec is None:
        return
    how = '确定摘要未写：不超过 3 句，维持 X 项 / 调整 Y 项 / 不做 Z 项，需领导重点拍板的 R-xx 清单'
    check_prose(ctx, sec, how)
    carrier = read_carrier(ctx, '3.1')
    rows = check_result_rows(ctx)
    check_alignment(ctx, rows)
    check_side_final(ctx, '3.3', carrier)
    check_side_final(ctx, '3.4', carrier)
    check_shape(ctx, carrier)
    check_fields(ctx)
    check_metrics(ctx)
    check_non_goals(ctx, [num for _, num, cells in rows if cell(cells, 3) in ('已否决', '暂不实现', '既有已覆盖')])
    check_terms(ctx)
    check_gate_6(ctx, status, rows)


def check_refs(ctx, status):
    '''引用完整性：R-xx / P-xx 必须已登记；不引用下游文档的章节号。'''
    doc, final = ctx.doc, status in FINAL_STATUSES
    skip = doc.sec('完成前自检')
    for i, raw in enumerate(doc.lines):
        if doc.fence[i] or is_quote(raw) or (skip and skip.start <= i < skip.end):
            continue
        line = re.sub(r'【[^】]*】', '', raw)  # 槽位文本里的示例编号不算引用
        m = DOWNSTREAM_RE.search(line)
        if m:
            ctx.report.fail('全文', '不要引用下游文档的章节号（%s）：跨档追溯只用 R-xx / P-xx 编号，证据留在下游'
                            % m.group(0), i + 1)
        for token in sorted(set(R_TOKEN_RE.findall(line))):
            if ctx.registry and int(token) not in ctx.registry:
                ctx.report.fail('全文', '引用了没有登记的诉求编号 R-%s（以 %s 为准）'
                                % (token, '§2.2' if ctx.breakdown else '§3.2'), i + 1)
        if final:
            for token in sorted(set(P_TOKEN_RE.findall(line))):
                if ctx.metrics and int(token) not in ctx.metrics:
                    ctx.report.fail('全文', '引用了没有登记的指标编号 P-%s（以 §4.3 为准）' % token, i + 1)


def print_manual(ctx):
    counts = Counter()
    for sec in ctx.doc.sections:
        n = sum(1 for line in own_lines(ctx.doc, sec) if re.match(r'>\s*-\s+\S', line))
        if n:
            counts[label(sec)] = n
    print()
    print('脚本只查格式。下列 `> 填写：` 规则共 %d 条，需按 SKILL.md「独立复核」逐条对照'
          '（脚本只覆盖其中能机械比对的部分）：' % sum(counts.values()))
    print('  ' + '、'.join('%s %d 条' % (k, v) for k, v in counts.items()))


def main():
    ap = argparse.ArgumentParser(description='需求文档（阶段 1-1）机械自检：对照模板逐项比对。')
    ap.add_argument('doc', help='待检查的需求文档')
    ap.add_argument('--template', help='模板路径（默认按本仓库目录结构查找 templates/ 下的一份）')
    ap.add_argument('--raw', help='原始需求原文的文件路径；`-` 表示从标准输入读')
    ap.add_argument('--require-effective', action='store_true', help='额外要求文档已生效')
    args = ap.parse_args()
    template = Path(args.template) if args.template else DEFAULT_TEMPLATE
    raw_text = sys.stdin.read() if args.raw == '-' else None
    try:
        tpl, doc = Text(template.read_text(encoding='utf-8')), Text(Path(args.doc).read_text(encoding='utf-8'))
        if args.raw and args.raw != '-':
            raw_text = Path(args.raw).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as e:
        print('读取失败：%s\n模板默认按本仓库目录结构查找，找不到时用 --template 指定。' % e)
        return 2
    pattern = title_pattern(tpl.headings[0][2]) if tpl.headings else None
    if pattern is None or any(tpl.sec(key) is None for key in NEEDED):
        print('模板里找不到检查器依赖的章节或【模块名】占位，模板可能已改版，检查器需要更新：%s' % template)
        return 3
    report = Reporter()
    ctx = Ctx(tpl, doc, report)
    ctx.pattern, ctx.path = pattern, args.doc
    print('文档：%s' % args.doc)
    module = check_structure(ctx)
    if module is None:
        report.dump()
        return 1
    check_names(ctx, module)
    status = read_status(ctx)
    state = status or DRAFT_STATUSES[0]
    print('状态：%s' % (status or '未填'))
    check_summary(ctx)
    check_revisions(ctx)
    check_sources(ctx, raw_text.splitlines() if raw_text else None)
    check_breakdown(ctx, state)
    if state in FINAL_STATUSES:
        check_final(ctx, state)
    check_refs(ctx, state)
    if args.require_effective and state != '人工确认通过':
        ctx.fail(ctx.doc.sec('需求概要'), '文档未生效（当前状态「%s」）：下游阶段只能以已生效的需求文档为依据' % state)
    print('检查结果：不合格 %d 项，提醒 %d 项' % (report.count('FAIL'), report.count('WARN')))
    report.dump()
    print_manual(ctx)
    return 1 if report.count('FAIL') else 0


if __name__ == '__main__':
    sys.exit(main())
