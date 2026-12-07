"""从人工测试点清单读取编号、标题与说明。"""

from __future__ import annotations

import io
from pathlib import Path
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .evaluation_case_fields import case_field_alias_key_set


_TITLES = ("测试点", "测试点名称", "测试点标题", "标题")
_IDS = ("测试点编号", "测试点ID", "编号", "ID")
_DETAILS = ("说明", "测试点说明")
_CASE_HEADERS = case_field_alias_key_set(("steps", "expected_result", "priority", "preconditions"))
_CASE_ACTIONS = case_field_alias_key_set(("steps", "expected_result"))
_SECTION = re.compile(r"^(?:人工|独立)?(?:补充测试点|测试点补充|测试点清单|测试点列表)(?:$|[\s，,：:（(])")
_MARKER = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+|\d+[、．]\s*)(?:\[[xX ]\]\s*)?")
_EXECUTION_STATUSES = {"PASS", "FAIL", "SKIP", "SKIPPED", "PENDING", "BLOCKED", "通过", "失败", "未执行", "阻塞", "跳过"}


def _cell(value: object) -> str:
    return "" if value is None else str(value).strip()


def _column(row: tuple, labels: tuple[str, ...]) -> int | None:
    for label in labels:
        if label in row:
            return row.index(label)
    return None


def _sheet_points(sheet):
    header = None
    section_column = None
    # 个别已有工作簿声明 A1:A1，实际行列以文件中存储的单元格为准。
    sheet.reset_dimensions()
    for values in sheet.values:
        row = tuple(map(_cell, values))
        filled = [i for i, value in enumerate(row) if value]
        if not filled:
            continue
        title_column = _column(row, _TITLES)
        separate_case_column = any(label in row for label in ("用例标题", "用例描述", "用例名称"))
        if title_column is not None and (_CASE_ACTIONS.isdisjoint(row) or separate_case_column):
            header = (title_column, _column(row, _IDS), _column(row, _DETAILS))
            section_column = None
            continue
        if len(filled) == 1 and _SECTION.match(row[filled[0]]):
            section_column = filled[0]
            header = None
            continue
        if len(set(row) & _CASE_HEADERS) >= 2:
            header = None
            section_column = None
            continue
        if section_column is not None:
            # 纯文本补充区在结构化用例行出现时结束。
            if filled == [section_column]:
                yield "", row[section_column], ""
            else:
                section_column = None
        elif header is not None:
            title_index, id_index, detail_index = header
            if title_index < len(row) and row[title_index]:
                identifier = row[id_index] if id_index is not None and id_index < len(row) else ""
                detail = row[detail_index] if detail_index is not None and detail_index < len(row) else ""
                yield identifier, row[title_index], detail


def _xlsx_points(content: bytes) -> list[tuple[str, str, str]]:
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            return [item for sheet in wb.worksheets if sheet.sheet_state == "visible" for item in _sheet_points(sheet)]
        finally:
            wb.close()
    except (BadZipFile, InvalidFileException, ParseError, OSError, KeyError, ValueError, EOFError) as exc:
        raise ValueError("无法读取 Excel 工作簿，请确认文件是有效的 .xlsx") from exc


def _text_points(content: bytes, markdown: bool) -> list[tuple[str, str, str]]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("文本测试点清单需使用 UTF-8 编码") from exc
    lines = []
    fence = ""
    for raw in text.splitlines():
        line = raw.strip()
        if markdown and line.startswith(("```", "~~~")):
            if not fence:
                fence = line[:3]
            elif line.startswith(fence):
                fence = ""
            continue
        if not line or fence or (markdown and re.match(r"^(?:#{1,6}(?:\s|$)|[-*_]{3,}$)", line)):
            continue
        if line in (*_TITLES, "测试点编号") or _SECTION.match(line):
            continue
        lines.append(line)
    if markdown and any(_MARKER.match(line) for line in lines):
        lines = [line for line in lines if _MARKER.match(line)]
    return [("", _MARKER.sub("", line).strip(), "") for line in lines]


def import_test_points(filename: str, content: bytes) -> list[dict]:
    """解析独立清单；保留显式编号，没有编号的项按源文件顺序编号。"""
    extension = Path(filename).suffix.lower()
    if extension == ".xlsx":
        rows = _xlsx_points(content)
    elif extension in {".txt", ".md"}:
        rows = _text_points(content, extension == ".md")
    else:
        raise ValueError("测试点文件支持 .xlsx、.txt 和 .md")
    selected = [(ref, title, detail) for ref, title, detail in rows if title and title.upper() not in _EXECUTION_STATUSES]
    if not selected:
        raise ValueError("没有读到人工测试点。Excel 请使用“测试点”或“标题”表头，文本请每行写一个测试点")
    assigned = {ref for ref, _, _ in selected if ref}
    if len(assigned) != sum(bool(ref) for ref, _, _ in selected):
        raise ValueError("测试点编号重复，请核对清单")
    points = []
    number = 1
    for identifier, title, detail in selected:
        if not identifier:
            while f"TP-{number}" in assigned:
                number += 1
            identifier = f"TP-{number}"
            number += 1
        points.append({"id": identifier, "title": title, **({"detail": detail} if detail else {})})
    return points
