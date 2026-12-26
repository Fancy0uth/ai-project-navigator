"""Rebuild anonymized example materials. Optional authoring dependencies: python-pptx, python-docx."""

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from pptx import Presentation

p = Path(__file__).resolve().parents[1] / "resources" / "trial-kit.zip"
p.parent.mkdir(exist_ok=True)
with ZipFile(p, "w", ZIP_DEFLATED) as z:
    deck = Presentation()
    for title, content in [
        ("校园循环杯｜入孵试用样例", "虚构团队 · 不含学生个人资料"),
        ("问题与验证", "以两处模拟服务点测试归还流程，记录借还数量。"),
        ("支持诉求", "希望中心协调一次导师指导及一次场地试用。"),
    ]:
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = content
    b = BytesIO()
    deck.save(b)
    z.writestr("入孵申请样例.pptx", b.getvalue())
    for name, entries in {
        "团队资料": ["团队名称：校园循环杯试用小组", "学生负责人：试用学生甲", "支持诉求：导师指导与场地"],
        "三个月路线图": ["第一个月：访谈和原型", "第二个月：试用验证", "第三个月：阶段评估"],
        "资金使用计划": ["模拟预算：人民币 10,000 元", "原型材料 6,000 元；试用与验证 4,000 元。"],
        "成员信息": ["负责人：林同学（虚构）", "产品成员：苏同学（虚构）"],
        "复评补件": ["上轮意见：说明试用指标。", "本轮补充：模拟参与者可独立完成一次归还，并记录操作时间。"],
    }.items():
        doc = Document()
        doc.add_heading(name, 0)
        doc.add_paragraph("浦创汇试用材料 · 全部为虚构信息")
        [doc.add_paragraph(i) for i in entries]
        b = BytesIO()
        doc.save(b)
        z.writestr(name + ".docx", b.getvalue())
print(p)
