import json
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

import backend.document_service as document_service
from backend.document_service import (
    DocumentError,
    ExtractionReport,
    extract_document_text,
    extract_document_with_report,
    read_text_bytes,
    read_text_file,
    validate_text,
)


def make_text_pdf(text: str | None) -> bytes:
    return make_text_pdf_pages([text])


def make_text_pdf_pages(texts: list[str | None]) -> bytes:
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=300, height=300)
        if text is not None:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            font_ref = writer._add_object(font)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
            )
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 12 Tf 72 240 Td (" + text.encode("ascii") + b") Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def make_docx() -> bytes:
    document = Document()
    document.add_paragraph("Project update")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Owner"
    table.cell(0, 1).text = "Rahul"
    document.add_paragraph("Next steps")
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def add_abstract_numbering(
    document: Document,
    levels: list[tuple[str, str]],
) -> str:
    numbering = document.part.numbering_part.element
    existing_ids = [
        int(item.get(qn("w:abstractNumId"))) for item in numbering.findall(qn("w:abstractNum"))
    ]
    abstract_id = str(max(existing_ids, default=-1) + 1)
    abstract = OxmlElement("w:abstractNum")
    abstract.set(qn("w:abstractNumId"), abstract_id)
    multi_level_type = OxmlElement("w:multiLevelType")
    multi_level_type.set(
        qn("w:val"),
        "multilevel" if len(levels) > 1 else "singleLevel",
    )
    abstract.append(multi_level_type)
    for level_number, (number_format, level_text) in enumerate(levels):
        level = OxmlElement("w:lvl")
        level.set(qn("w:ilvl"), str(level_number))
        start = OxmlElement("w:start")
        start.set(qn("w:val"), "1")
        number_format_element = OxmlElement("w:numFmt")
        number_format_element.set(qn("w:val"), number_format)
        text = OxmlElement("w:lvlText")
        text.set(qn("w:val"), level_text)
        level.extend([start, number_format_element, text])
        abstract.append(level)
    first_number = numbering.find(qn("w:num"))
    if first_number is None:
        numbering.append(abstract)
    else:
        numbering.insert(numbering.index(first_number), abstract)
    return abstract_id


def add_numbering_instance(
    document: Document,
    abstract_id: str,
    *,
    start_override: int | None = None,
    level_start_override: int | None = None,
) -> str:
    numbering = document.part.numbering_part.element
    existing_ids = [int(item.get(qn("w:numId"))) for item in numbering.findall(qn("w:num"))]
    num_id = str(max(existing_ids, default=0) + 1)
    number = OxmlElement("w:num")
    number.set(qn("w:numId"), num_id)
    abstract_reference = OxmlElement("w:abstractNumId")
    abstract_reference.set(qn("w:val"), abstract_id)
    number.append(abstract_reference)
    if start_override is not None or level_start_override is not None:
        override = OxmlElement("w:lvlOverride")
        override.set(qn("w:ilvl"), "0")
        if level_start_override is not None:
            level = OxmlElement("w:lvl")
            level.set(qn("w:ilvl"), "0")
            start = OxmlElement("w:start")
            start.set(qn("w:val"), str(level_start_override))
            level.append(start)
            override.append(level)
        if start_override is not None:
            start_override_element = OxmlElement("w:startOverride")
            start_override_element.set(qn("w:val"), str(start_override))
            override.append(start_override_element)
        number.append(override)
    numbering.append(number)
    return num_id


def add_numbered_paragraph(
    document: Document,
    text: str,
    num_id: str,
    level: int = 0,
) -> None:
    paragraph = document.add_paragraph(text)
    num_pr = OxmlElement("w:numPr")
    level_element = OxmlElement("w:ilvl")
    level_element.set(qn("w:val"), str(level))
    number_element = OxmlElement("w:numId")
    number_element.set(qn("w:val"), num_id)
    num_pr.extend([level_element, number_element])
    paragraph._p.get_or_add_pPr().append(num_pr)


def test_accepts_valid_text_and_utf8_bom() -> None:
    assert validate_text("A document", 100) == "A document"
    assert read_text_bytes(b"\xef\xbb\xbfA document", 100) == "A document"


def test_rejects_empty_input() -> None:
    with pytest.raises(DocumentError, match="empty"):
        validate_text(" \n\t", 100)


def test_rejects_invalid_utf8() -> None:
    with pytest.raises(DocumentError, match="UTF-8"):
        read_text_bytes(b"\xff\xfe\x81", 100)


def test_rejects_oversized_text_and_upload() -> None:
    with pytest.raises(DocumentError, match="size limit"):
        validate_text("too long", 3)
    with pytest.raises(DocumentError, match="size limit"):
        read_text_bytes(b"too long", 3)


def test_reads_text_file(tmp_path: Path) -> None:
    document = tmp_path / "brief.txt"
    document.write_text("Project update", encoding="utf-8")
    assert read_text_file(document, 100) == "Project update"


def test_missing_file_and_unsupported_format_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(DocumentError, match="does not exist"):
        read_text_file(tmp_path / "missing.txt", 100)

    pdf = tmp_path / "document.pdf"
    pdf.write_text("not a PDF", encoding="utf-8")
    with pytest.raises(DocumentError, match="Only plain-text"):
        read_text_file(pdf, 100)


def test_extracts_unicode_txt_upload() -> None:
    assert extract_document_text("Résumé – 更新".encode(), "notes.txt", 100) == ("Résumé – 更新")


def test_extracts_selectable_pdf_text() -> None:
    assert extract_document_text(make_text_pdf("Project update"), "brief.pdf", 1000) == (
        "Project update"
    )


def test_reports_all_pages_and_pre_join_character_counts() -> None:
    text, report = extract_document_with_report(
        make_text_pdf_pages(["First page", "Second page"]),
        "brief.pdf",
        10000,
    )

    assert text == "First page\n\nSecond page"
    assert report.total_pages == 2
    assert report.processed_pages == 2
    assert report.failed_pages == []
    assert report.zero_text_pages == []
    assert report.page_character_counts == [10, 11]
    assert report.total_extracted_characters == 21
    assert report.ocr_status == "not_run"


def test_reports_zero_text_pdf_pages_without_dropping_the_diagnostic() -> None:
    text, report = extract_document_with_report(
        make_text_pdf_pages(["First page", None, "Third page"]),
        "mixed.pdf",
        10000,
    )

    assert text == "First page\n\nThird page"
    assert report.total_pages == 3
    assert report.processed_pages == 3
    assert report.zero_text_pages == [2]
    assert report.page_character_counts == [10, 0, 10]
    assert report.total_extracted_characters == 20
    assert any("page 2 contains no selectable text" in warning for warning in report.warnings)


def test_reports_page_extraction_failures_without_analyzing_partial_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakePage:
        images: list[object] = []

        def __init__(
            self,
            text: str | None = None,
            error: Exception | None = None,
        ) -> None:
            self.text = text
            self.error = error

        def extract_text(self) -> str | None:
            if self.error is not None:
                raise self.error
            return self.text

    class FakeReader:
        is_encrypted = False
        pages = [
            FakePage("First page"),
            FakePage(error=RuntimeError("broken page stream")),
            FakePage("Third page"),
        ]

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

    monkeypatch.setattr(document_service, "PdfReader", FakeReader)
    with pytest.raises(DocumentError, match="One or more PDF pages") as exc_info:
        extract_document_with_report(b"%PDF-1.4", "partial.pdf", 1000)

    report = exc_info.value.extraction_report
    assert report is not None
    assert report.total_pages == 3
    assert report.processed_pages == 2
    assert report.failed_pages is not None
    assert report.zero_text_pages == []
    assert [
        (failure.page_number, failure.error_type, failure.message)
        for failure in report.failed_pages
    ] == [(2, "RuntimeError", "broken page stream")]
    assert report.page_character_counts == [10, None, 10]
    assert any("broken page stream" in warning for warning in report.warnings)
    serialized = json.loads(json.dumps(report.to_dict()))
    assert serialized["failed_pages"][0]["message"] == "broken page stream"


def test_reports_pdf_without_selectable_text_as_ocr_unsupported() -> None:
    with pytest.raises(
        DocumentError,
        match="Scanned PDFs requiring OCR",
    ) as exc_info:
        extract_document_text(make_text_pdf(None), "scan.pdf", 1000)
    assert exc_info.value.extraction_report is not None
    assert exc_info.value.extraction_report.zero_text_pages == [1]
    assert exc_info.value.extraction_report.ocr_status == "not_run"


def test_rejects_malformed_pdf() -> None:
    with pytest.raises(
        DocumentError,
        match="malformed|valid PDF signature",
    ) as exc_info:
        extract_document_text(b"%PDF-1.4\nnot a real PDF", "broken.pdf", 1000)
    assert exc_info.value.extraction_report is not None
    assert exc_info.value.extraction_report.original_filename == "broken.pdf"


def test_extracts_docx_paragraphs_and_table_in_document_order() -> None:
    text, report = extract_document_with_report(make_docx(), "brief.docx", 100000)

    assert text == (
        "[Document body]\n"
        "Project update\n"
        "[Table 1]\n"
        "  Row 1:\n"
        "    Cell 1:\n"
        "      Owner\n"
        "    Cell 2:\n"
        "      Rahul\n"
        "Next steps"
    )
    assert report.paragraph_count == 4
    assert report.extracted_paragraph_count == 4
    assert report.table_count == 1
    assert report.extracted_table_count == 1
    assert report.extracted_table_row_count == 1
    assert report.image_resource_count == 0
    assert "tables" in report.detected_structures
    assert "tables" in report.extracted_structures
    assert report.unsupported_structures == []
    serialized = json.loads(json.dumps(report.to_dict()))
    assert serialized["extracted_table_count"] == 1
    assert serialized["unsupported_structures"] == []


def test_extracts_docx_header_nested_table_numbering_and_reports_image_content() -> None:
    document = Document()
    document.add_paragraph("Numbered item", style="List Number")
    document.sections[0].header.paragraphs[0].text = "Header text"
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).add_table(rows=1, cols=1).cell(0, 0).text = "Nested cell"
    image = Image.new("RGB", (1, 1))
    image_bytes = BytesIO()
    image.save(image_bytes, format="PNG")
    document.add_picture(BytesIO(image_bytes.getvalue()))
    document.add_picture(BytesIO(image_bytes.getvalue()))
    output = BytesIO()
    document.save(output)
    saved_document = Document(BytesIO(output.getvalue()))

    text, report = extract_document_with_report(
        output.getvalue(),
        "structures.docx",
        100000,
    )

    assert report.table_count == 2
    assert report.extracted_table_count == 2
    assert len(saved_document.element.body.xpath(".//a:blip")) == 2
    assert report.image_resource_count == 1
    assert "[Header: default header, section 1]" in text
    assert "Header text" in text
    assert "1. Numbered item" in text
    assert "[Table 2]" in text
    assert "Nested cell" in text
    assert "headers" in report.detected_structures
    assert "header text" in report.extracted_structures
    assert "tables" in report.extracted_structures
    assert "numbered list labels" in report.extracted_structures
    assert any(
        "Embedded image relationships were detected" in warning for warning in report.warnings
    )
    assert "embedded image content" in report.unsupported_structures


def test_extracts_linked_and_section_specific_headers_and_footers_once() -> None:
    document = Document()
    document.add_paragraph("Section one body")
    first_section = document.sections[0]
    first_section.header.paragraphs[0].text = "Shared header"
    first_section.footer.paragraphs[0].text = "Shared footer"

    linked_section = document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("Section two body")
    assert linked_section.header.is_linked_to_previous
    assert linked_section.footer.is_linked_to_previous

    independent_section = document.add_section(WD_SECTION.NEW_PAGE)
    independent_section.header.is_linked_to_previous = False
    independent_section.footer.is_linked_to_previous = False
    independent_section.header.paragraphs[0].text = "Section three header"
    independent_section.footer.paragraphs[0].text = "Section three footer"
    document.add_paragraph("Section three body")
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "sections.docx",
        100000,
    )

    assert text.count("Shared header") == 1
    assert text.count("Shared footer") == 1
    assert "Section three header" in text
    assert "Section three footer" in text
    assert text.index("[Document body]") < text.index(
        "[Section-specific headers and footers; not interleaved with body reading order]"
    )
    assert "[Header: default header, section 1; default header, section 2]" in text
    assert "[Header: default header, section 3]" in text
    assert "[Footer: default footer, section 1; default footer, section 2]" in text
    assert "[Footer: default footer, section 3]" in text
    assert "headers" in report.detected_structures
    assert "footers" in report.detected_structures
    assert "header text" in report.extracted_structures
    assert "footer text" in report.extracted_structures
    assert report.unsupported_structures == []


def test_first_page_and_even_page_headers_and_footers_follow_section_settings() -> None:
    document = Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "Default header"
    section.footer.paragraphs[0].text = "Default footer"
    section.first_page_header.paragraphs[0].text = "First-page header"
    section.first_page_footer.paragraphs[0].text = "First-page footer"
    section.even_page_header.paragraphs[0].text = "Even-page header"
    section.even_page_footer.paragraphs[0].text = "Even-page footer"

    def extract() -> str:
        output = BytesIO()
        document.save(output)
        return extract_document_with_report(
            output.getvalue(),
            "header-variants.docx",
            100000,
        )[0]

    default_text = extract()
    assert "Default header" in default_text
    assert "Default footer" in default_text
    assert "First-page header" not in default_text
    assert "First-page footer" not in default_text
    assert "Even-page header" not in default_text
    assert "Even-page footer" not in default_text

    section.different_first_page_header_footer = True
    document.settings.odd_and_even_pages_header_footer = True
    enabled_text = extract()
    for variant in (
        "Default header",
        "Default footer",
        "First-page header",
        "First-page footer",
        "Even-page header",
        "Even-page footer",
    ):
        assert variant in enabled_text
    assert "[Header: first-page header, section 1]" in enabled_text
    assert "[Header: even-page header, section 1]" in enabled_text
    assert "[Footer: first-page footer, section 1]" in enabled_text
    assert "[Footer: even-page footer, section 1]" in enabled_text


def test_preserves_merged_and_empty_table_cells() -> None:
    document = Document()
    table = document.add_table(rows=2, cols=3)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Merged title"
    table.cell(0, 2).text = "Vertical header"
    table.cell(1, 0).text = "Left value"
    table.cell(1, 1).text = ""
    table.cell(0, 2).merge(table.cell(1, 2))
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "merged.docx",
        100000,
    )

    assert text.count("Merged title") == 1
    assert "Cell 1 (spans 2 columns):" in text
    assert "Cell 3:\n      Vertical header" in text
    assert "Cell 2:\n      [Empty]" in text
    assert "[Merged cell continuation]" in text
    assert report.table_count == report.extracted_table_count == 1
    assert report.extracted_table_row_count == 2


def test_preserves_numbered_and_bulleted_labels_from_direct_and_inherited_numbering() -> None:
    document = Document()
    document.add_paragraph("First inherited number", style="List Number")
    direct_numbered = document.add_paragraph("Second direct number")
    inherited_num_pr = document.styles["List Number"]._element.pPr.find(qn("w:numPr"))
    num_id = inherited_num_pr.find(qn("w:numId")).get(qn("w:val"))
    num_pr = OxmlElement("w:numPr")
    level = OxmlElement("w:ilvl")
    level.set(qn("w:val"), "0")
    number = OxmlElement("w:numId")
    number.set(qn("w:val"), num_id)
    num_pr.extend([level, number])
    direct_numbered._p.get_or_add_pPr().append(num_pr)
    document.add_paragraph("Third inherited number", style="List Number")
    document.add_paragraph("Bullet item", style="List Bullet")
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "lists.docx",
        100000,
    )

    assert "1. First inherited number" in text
    assert "2. Second direct number" in text
    assert "3. Third inherited number" in text
    assert "• Bullet item" in text
    assert "numbered list labels" in report.extracted_structures
    assert "bulleted list labels" in report.extracted_structures
    assert not any("labels could not be determined" in warning for warning in report.warnings)


def test_interleaved_numbering_instances_restart_and_apply_overrides() -> None:
    document = Document()
    abstract_id = add_abstract_numbering(document, [("decimal", "%1.")])
    first_list = add_numbering_instance(document, abstract_id)
    second_list = add_numbering_instance(document, abstract_id)
    restarted_list = add_numbering_instance(document, abstract_id)
    partial_level_override = add_numbering_instance(
        document,
        abstract_id,
        level_start_override=7,
    )
    start_override = add_numbering_instance(
        document,
        abstract_id,
        start_override=4,
    )
    add_numbered_paragraph(document, "First list item one", first_list)
    add_numbered_paragraph(document, "Second list item one", second_list)
    add_numbered_paragraph(document, "First list item two", first_list)
    add_numbered_paragraph(document, "Second list item two", second_list)
    add_numbered_paragraph(document, "Restarted list item", restarted_list)
    add_numbered_paragraph(document, "Partial level override item", partial_level_override)
    add_numbered_paragraph(document, "Start override item", start_override)
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "interleaved-lists.docx",
        100000,
    )

    for expected in (
        "1. First list item one",
        "1. Second list item one",
        "2. First list item two",
        "2. Second list item two",
        "1. Restarted list item",
        "7. Partial level override item",
        "4. Start override item",
    ):
        assert expected in text
    assert "numbered list labels" in report.extracted_structures
    assert "numbered list labels" not in report.unsupported_structures


def test_resolves_nested_numbering_and_restarts_child_level() -> None:
    document = Document()
    abstract_id = add_abstract_numbering(
        document,
        [("decimal", "%1."), ("lowerLetter", "%1.%2.")],
    )
    num_id = add_numbering_instance(document, abstract_id)
    add_numbered_paragraph(document, "Parent one", num_id, level=0)
    add_numbered_paragraph(document, "Child one", num_id, level=1)
    add_numbered_paragraph(document, "Child two", num_id, level=1)
    add_numbered_paragraph(document, "Parent two", num_id, level=0)
    add_numbered_paragraph(document, "Child after restart", num_id, level=1)
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "nested-numbering.docx",
        100000,
    )

    for expected in (
        "1. Parent one",
        "1.a. Child one",
        "1.b. Child two",
        "2. Parent two",
        "2.a. Child after restart",
    ):
        assert expected in text
    assert "numbered list labels" in report.extracted_structures
    assert report.unsupported_structures == []


def test_omits_unsupported_numbering_format_and_reports_it() -> None:
    document = Document()
    abstract_id = add_abstract_numbering(document, [("ordinal", "%1.")])
    num_id = add_numbering_instance(document, abstract_id)
    add_numbered_paragraph(document, "Unsupported ordinal item", num_id)
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "unsupported-numbering.docx",
        100000,
    )

    assert "Unsupported ordinal item" in text
    assert "1. Unsupported ordinal item" not in text
    assert "numbered list labels" in report.unsupported_structures
    assert any("labels could not be determined" in warning for warning in report.warnings)


def test_does_not_invent_unresolvable_bullet_glyph() -> None:
    document = Document()
    document.add_paragraph("Bullet without known glyph", style="List Bullet")
    style_num_pr = document.styles["List Bullet"]._element.pPr.find(qn("w:numPr"))
    num_id = style_num_pr.find(qn("w:numId")).get(qn("w:val"))
    number = next(
        item
        for item in document.part.numbering_part.element.findall(qn("w:num"))
        if item.get(qn("w:numId")) == num_id
    )
    abstract_id = number.find(qn("w:abstractNumId")).get(qn("w:val"))
    abstract = next(
        item
        for item in document.part.numbering_part.element.findall(qn("w:abstractNum"))
        if item.get(qn("w:abstractNumId")) == abstract_id
    )
    level = abstract.find(qn("w:lvl"))
    fonts = level.find(qn("w:rPr")).find(qn("w:rFonts"))
    fonts.set(qn("w:ascii"), "UnknownSymbolFont")
    output = BytesIO()
    document.save(output)

    text, report = extract_document_with_report(
        output.getvalue(),
        "unknown-bullet.docx",
        100000,
    )

    assert "Bullet without known glyph" in text
    assert "• Bullet without known glyph" not in text
    assert "bulleted list labels" in report.unsupported_structures
    assert any("labels could not be determined" in warning for warning in report.warnings)


def test_reports_multiple_unsupported_docx_structures() -> None:
    document = Document()
    document.add_paragraph("Visible paragraph")

    inserted = OxmlElement("w:ins")
    inserted.set(qn("w:id"), "1")
    inserted.set(qn("w:author"), "Author")
    inserted.set(qn("w:date"), "2026-01-01T00:00:00Z")
    inserted_run = OxmlElement("w:r")
    inserted_text = OxmlElement("w:t")
    inserted_text.text = "Tracked insertion"
    inserted_run.append(inserted_text)
    inserted.append(inserted_run)
    document.paragraphs[0]._p.append(inserted)

    reference_paragraph = document.add_paragraph()
    reference_run = OxmlElement("w:r")
    footnote_reference = OxmlElement("w:footnoteReference")
    footnote_reference.set(qn("w:id"), "1")
    reference_run.append(footnote_reference)
    reference_paragraph._p.append(reference_run)

    textbox_run = OxmlElement("w:r")
    drawing = OxmlElement("w:drawing")
    textbox = OxmlElement("w:txbxContent")
    textbox_paragraph = OxmlElement("w:p")
    textbox_text_run = OxmlElement("w:r")
    textbox_text = OxmlElement("w:t")
    textbox_text.text = "Text box content"
    textbox_text_run.append(textbox_text)
    textbox_paragraph.append(textbox_text_run)
    textbox.append(textbox_paragraph)
    drawing.append(textbox)
    textbox_run.append(drawing)
    document.paragraphs[0]._p.append(textbox_run)

    content_control = OxmlElement("w:sdt")
    content = OxmlElement("w:sdtContent")
    controlled_paragraph = OxmlElement("w:p")
    controlled_run = OxmlElement("w:r")
    controlled_text = OxmlElement("w:t")
    controlled_text.text = "Content control text"
    controlled_run.append(controlled_text)
    controlled_paragraph.append(controlled_run)
    content.append(controlled_paragraph)
    content_control.append(content)
    document.element.body.insert(0, content_control)

    output = BytesIO()
    document.save(output)
    text, report = extract_document_with_report(
        output.getvalue(),
        "unsupported.docx",
        100000,
    )

    assert "Visible paragraph" in text
    assert "Tracked insertion" not in text
    assert "Text box content" not in text
    assert "Content control text" not in text
    assert {
        "tracked changes",
        "footnotes",
        "text boxes",
        "content controls",
    }.issubset(report.unsupported_structures)
    assert any("not extracted: tracked changes" in warning for warning in report.warnings)


def test_rejects_docx_without_readable_text() -> None:
    document = Document()
    output = BytesIO()
    document.save(output)

    with pytest.raises(DocumentError, match="empty") as exc_info:
        extract_document_text(output.getvalue(), "empty.docx", 100000)
    assert exc_info.value.extraction_report is not None
    assert exc_info.value.extraction_report.paragraph_count == 0
    assert exc_info.value.extraction_report.table_count == 0
    assert exc_info.value.extraction_report.total_extracted_characters == 0


def test_reports_unknown_metrics_for_plain_text_and_serializes_to_json() -> None:
    text, report = extract_document_with_report(
        "Résumé".encode(),
        "notes.txt",
        100,
    )

    assert text == "Résumé"
    assert isinstance(report, ExtractionReport)
    assert report.file_format == "txt"
    assert report.total_pages is None
    assert report.processed_pages is None
    assert report.failed_pages is None
    assert report.page_character_counts is None
    assert report.paragraph_count is None
    assert report.extracted_paragraph_count is None
    assert report.table_count is None
    assert report.extracted_table_count is None
    assert report.extracted_table_row_count is None
    assert report.image_resource_count == 0
    assert report.detected_structures is None
    assert report.extracted_structures is None
    assert report.unsupported_structures is None
    assert report.total_extracted_characters == 6
    assert json.loads(json.dumps(report.to_dict()))["original_filename"] == "notes.txt"


def test_empty_upload_error_keeps_a_serializable_report() -> None:
    with pytest.raises(DocumentError, match="empty") as exc_info:
        extract_document_with_report(b"", "empty.txt", 100)

    report = exc_info.value.extraction_report
    assert report is not None
    assert report.original_filename == "empty.txt"
    assert report.total_extracted_characters == 0
    assert json.loads(json.dumps(report.to_dict()))["warnings"]


def test_rejects_malformed_docx() -> None:
    with pytest.raises(DocumentError, match="DOCX") as exc_info:
        extract_document_text(b"PK\x03\x04invalid archive", "broken.docx", 1000)
    assert exc_info.value.extraction_report is not None
    assert exc_info.value.extraction_report.original_filename == "broken.docx"


def test_rejects_empty_and_unsupported_uploads() -> None:
    with pytest.raises(DocumentError, match="empty"):
        extract_document_text(b"", "empty.txt", 100)
    with pytest.raises(DocumentError, match="Unsupported document type"):
        extract_document_text(b"content", "notes.rtf", 100)


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("large.txt", b"long"),
        ("large.pdf", b"%PDF-1.4" + b"x" * 10),
        ("large.docx", b"PK" + b"x" * 10),
    ],
)
def test_rejects_oversized_upload_before_parsing(
    filename: str,
    content: bytes,
) -> None:
    max_size_bytes = 3 if filename.endswith(".txt") else 5
    with pytest.raises(DocumentError, match="size limit") as exc_info:
        extract_document_text(content, filename, max_size_bytes)
    assert exc_info.value.extraction_report is not None
    assert exc_info.value.extraction_report.original_filename == filename


def test_rejects_wrong_file_signature_for_binary_formats() -> None:
    with pytest.raises(DocumentError, match="valid PDF signature"):
        extract_document_text(b"not PDF text", "fake.pdf", 100)

    with pytest.raises(DocumentError, match="valid DOCX"):
        extract_document_text(b"not a zip file", "fake.docx", 100)
