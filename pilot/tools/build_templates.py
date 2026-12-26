"""Rebuild the editable, unfilled application kit. Authoring only: python-pptx, python-docx."""

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from pptx import Presentation
from pptx.dml.color import RGBColor as SlideRGB
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches
from pptx.util import Pt as SlidePt

GREEN, TEXT, MUTED = "133E34", "17372F", "476155"
FONT = "Microsoft YaHei"
OUT = Path(__file__).resolve().parents[1] / "resources" / "application-kit.zip"


def serialize(document):
    data = BytesIO()
    document.save(data)
    return data.getvalue()


def application():
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    deck.core_properties.author = "创新创业管理中心"
    deck.core_properties.title = "浦创汇 · 入孵申请"
    slides = [
        (
            "项目名称",
            "用一句话说明，你们为谁解决什么问题。",
            [
                ("学生负责人", "填写姓名及所在学院"),
                ("团队", "填写团队名称、成员与主要分工"),
                ("申请信息", "填写申请日期和团队联系渠道"),
            ],
        ),
        (
            "需求与现状",
            "介绍一个你们亲身观察过的实际场景。",
            [
                ("目标用户", "谁在什么情境下遇到了问题？"),
                ("现有做法", "他们目前如何解决，有什么不便？"),
                ("判断依据", "列出观察、访谈或测试结果，注明样本量和时间。"),
            ],
        ),
        (
            "方案与进展",
            "说明你们已经做了什么，以及如何判断它是否可行。",
            [
                ("核心方案", "描述产品或服务的使用流程。"),
                ("已有进展", "放入原型、测试数据或用户反馈，标明来源。"),
                ("待验证问题", "指出最不确定的假设和准备验证的方法。"),
            ],
        ),
        (
            "三个月计划",
            "每个月写清一项可检查的成果和负责成员。",
            [
                ("第一个月", "填写目标、执行动作与判断标准。"),
                ("第二个月", "填写目标、执行动作与判断标准。"),
                ("第三个月", "填写目标、执行动作与判断标准。"),
            ],
        ),
        (
            "团队与支持需求",
            "说明团队具备的能力和希望中心协助的事项。",
            [
                ("团队分工", "介绍关键成员的经验、职责和投入时间。"),
                ("资源需求", "列明导师方向、场地、设备、预计使用时间等。"),
                ("预期结果", "获得支持后，如何验证成果并向中心反馈？"),
            ],
        ),
    ]
    for index, (title, subtitle, lines) in enumerate(slides, 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])

        def text(x, y, w, h, content, size, color=TEXT, bold=False):
            shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
            tf = shape.text_frame
            tf.word_wrap = True
            tf.margin_left = tf.margin_right = 0
            p = tf.paragraphs[0]
            run = p.add_run()
            run.text = content
            run.font.name = FONT
            run.font.size = SlidePt(size)
            run.font.bold = bold
            run.font.color.rgb = SlideRGB.from_string(color)

        def rule(y):
            shape = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, Inches(0.86), Inches(y), Inches(11.62), Inches(0.015)
            )
            shape.fill.solid()
            shape.fill.fore_color.rgb = SlideRGB.from_string("C7D8CC")
            shape.line.fill.background()

        text(0.86, 0.42, 9, 0.43, "浦创汇   /   入孵申请", 14, GREEN, True)
        text(11.55, 0.42, 1, 0.43, f"{index} / {len(slides)}", 13, MUTED)
        text(0.86, 1.02, 11.65, 0.82, title, 34, GREEN, True)
        text(0.86, 1.99, 11.5, 0.66, subtitle, 18, MUTED)
        for row, (heading, instruction) in enumerate(lines):
            y = 2.93 + row * 1.13
            rule(y)
            text(0.86, y + 0.23, 2.32, 0.72, heading, 17, GREEN, True)
            text(3.33, y + 0.23, 9.15, 0.76, instruction, 17, MUTED)
        rule(6.32)
        text(0.86, 6.65, 11.3, 0.42, "请将提示替换为项目内容，可按需增减页面。", 12, MUTED)
    return serialize(deck)


def document(title, intro, rows, header=None, lines=0):
    doc = Document()
    doc.core_properties.author = "创新创业管理中心"
    doc.core_properties.title = title
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.1)
    section.top_margin, section.bottom_margin = Cm(2), Cm(2)
    style = doc.styles["Normal"]
    style.font.name = FONT
    style.font.size = Pt(11)
    style.font.color.rgb = RGBColor.from_string(TEXT)
    style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
    style.paragraph_format.space_after = Pt(5)
    style.paragraph_format.line_spacing = 1.25

    def add(p, content, size=11, color=TEXT, bold=False):
        run = p.add_run(content)
        run.font.size = Pt(size)
        run.font.color.rgb = RGBColor.from_string(color)
        run.bold = bold
        return run

    add(section.header.paragraphs[0], "浦创汇    /    创新创业管理中心", 9, GREEN, True)
    add(doc.add_paragraph(), title, 21, GREEN, True)
    add(doc.add_paragraph(), intro, 10, MUTED)
    add(doc.add_paragraph(), "项目名称　___________________　   学生负责人　___________", 11)
    for label, hint in rows:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(9)
        add(p, label, 13, GREEN, True)
        add(doc.add_paragraph(), hint, 10, MUTED)
        answer = doc.add_paragraph()
        answer.paragraph_format.space_after = Pt(16)
        add(answer, "请在此填写", 11, MUTED)
    if header:
        table = doc.add_table(rows=1 + lines, cols=len(header))
        table.style = "Table Grid"
        for i, row in enumerate(table.rows):
            row.height = Cm(1.4 if i else 1.1)
            for j, cell in enumerate(row.cells):
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                p = cell.paragraphs[0]
                p.paragraph_format.space_after = Pt(0)
                if i == 0:
                    fill = OxmlElement("w:shd")
                    fill.set(qn("w:fill"), "E4EEE4")
                    cell._tc.get_or_add_tcPr().append(fill)
                    add(p, header[j], 10, GREEN, True)
        doc.add_paragraph()
    add(section.footer.paragraphs[0], "填写前请删除提示文字。请仅提供办理所需的资料。", 9, MUTED)
    return serialize(doc)


def build():
    entries = {
        "入孵申请.pptx": application(),
        "团队资料.docx": document(
            "团队资料",
            "入孵申请时，与 PPT 一并提交。",
            [
                ("团队简介", "简述组建时间、项目缘起、主要成员和优势。"),
                ("问题与解决方案", "说明目标用户、应用场景、已有方案与改进方向。"),
                ("已有基础", "列出成果或验证记录，注明时间与来源。"),
                ("申请支持", "描述希望中心提供的资源、时间和预期结果。"),
            ],
        ),
        "三个月路线图.docx": document(
            "三个月技术与商业路线图",
            "签署阶段提交。每个月分别填写技术目标、商业验证、负责人和验收依据。",
            [
                ("第一个月", "计划解决什么问题？用什么成果证明完成？"),
                ("第二个月", "准备开展哪轮验证？如何根据结果调整？"),
                ("第三个月", "将向项目导师提交哪些可核查的成果？"),
                ("风险与协作", "列出主要风险、依赖资源及备选安排。"),
            ],
        ),
        "资金使用计划.docx": document(
            "资金使用计划",
            "签署阶段提交。以元为单位，按用途分行填写，可自行增加行。",
            [
                ("计划总额与依据", "列出各项预算合计，并说明测算依据。"),
            ],
            ["支出项目", "用途说明", "金额（元）", "计划月份", "经办成员"],
            7,
        ),
        "团队成员信息.docx": document(
            "团队成员信息",
            "签署阶段提交。请向成员说明用途，勿填写证件号码或银行信息。",
            [],
            ["姓名", "学院或专业", "项目角色", "主要职责", "投入时间"],
            9,
        ),
        "复评补件.docx": document(
            "复评补件说明",
            "根据本轮 Pitch 意见逐项回应。保留原始记录，注明补充材料对应的轮次。",
            [
                ("评审轮次和意见", "填写会议日期、轮次和要求补充的内容。"),
                ("本次修改", "说明每项意见的处理方式及最新结论。"),
                ("补充证据", "列明文件名、版本、关键页码及采集时间。"),
                ("后续计划", "说明尚待确认的事项、责任人和时间安排。"),
            ],
        ),
    }
    OUT.parent.mkdir(exist_ok=True)
    with ZipFile(OUT, "w", ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    print(f"Built {len(entries)} blank templates in {OUT.name}")


if __name__ == "__main__":
    build()
