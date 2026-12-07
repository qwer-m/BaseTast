import io
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from modules.agent_platform.evaluation_test_point_import import import_test_points


SOURCE = Path(__file__).with_name("fixtures") / "run9_human_revised_real.xlsx"


@pytest.fixture(scope="module")
def point_titles():
    wb = load_workbook(SOURCE, read_only=True)
    try:
        return [row[0] for row in wb.active.iter_rows(min_row=55, max_row=57, max_col=1, values_only=True)]
    finally:
        wb.close()


def workbook_bytes(book):
    content = io.BytesIO()
    book.save(content)
    book.close()
    return content.getvalue()


def test_complete_real_revised_workbook_only_imports_the_three_explicit_points(point_titles):
    points = import_test_points(SOURCE.name, SOURCE.read_bytes())
    assert points == [{"id": f"TP-{i}", "title": title} for i, title in enumerate(point_titles, 1)]
    assert point_titles[0].startswith("ops销售提成变动")
    assert point_titles[1].startswith("小程序进行机构开通时")
    assert point_titles[2].startswith("二级分销机构新建后")


def test_multiple_sheets_and_preserving_detail_and_identifiers(point_titles):
    # 将相同的真实测试点分别排成两种可识别的清单布局。
    wb = Workbook()
    wb.active.append(["测试点", "说明"])
    wb.active.append([point_titles[0], None])
    second = wb.create_sheet()
    second.append(["说明", "测试点编号", "标题"])
    second.append([point_titles[2], "TP-1", point_titles[1]])
    assert import_test_points("测试点.xlsx", workbook_bytes(wb)) == [
        {"id": "TP-2", "title": point_titles[0]},
        {"id": "TP-1", "title": point_titles[1], "detail": point_titles[2]},
    ]


def test_unannotated_execution_table_is_not_a_point_list():
    wb = load_workbook(SOURCE)
    wb.active.delete_rows(54, wb.active.max_row)
    with pytest.raises(ValueError, match="没有读到人工测试点"):
        import_test_points(SOURCE.name, workbook_bytes(wb))


def test_text_and_markdown_lists_preserve_real_points(point_titles):
    text = "\r\n\r\n".join(point_titles)
    markdown = "# 机构管理\n\n测试点清单\n\n" + "\n".join(f"- [ ] {item}" for item in point_titles)
    points = import_test_points("测试点.txt", text.encode("utf-8-sig"))
    assert points == import_test_points("测试点.MD", markdown.encode("utf-8"))
    assert [item["title"] for item in points] == point_titles


def test_conflicting_number_in_point_table(point_titles):
    wb = Workbook()
    wb.active.append(["编号", "测试点"])
    for title in point_titles:
        wb.active.append(["TP-1", title])
    with pytest.raises(ValueError, match="编号重复"):
        import_test_points("测试点.xlsx", workbook_bytes(wb))


def test_unreadable_workbook():
    with pytest.raises(ValueError, match="有效的 .xlsx"):
        import_test_points("测试点.xlsx", SOURCE.read_bytes()[:30])
