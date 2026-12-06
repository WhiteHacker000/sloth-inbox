import re
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from io import BytesIO
from pathlib import Path
from typing import Literal
from zipfile import is_zipfile

from docx import Document
from docx.document import Document as DocumentObject
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from docx.oxml.xmlchemy import BaseOxmlElement
from docx.section import _Footer, _Header
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from pypdf import PdfReader


@dataclass(frozen=True)
class PageExtractionFailure:
    page_number: int
    error_type: str
    message: str


@dataclass
class ExtractionReport:
    """DOCX detected and extracted counts are separate; image counts are resources."""

    original_filename: str
    file_format: str | None
    total_pages: int | None = None
    processed_pages: int | None = None
    failed_pages: list[PageExtractionFailure] | None = None
    zero_text_pages: list[int] | None = None
    page_character_counts: list[int | None] | None = None
    total_extracted_characters: int | None = None
    paragraph_count: int | None = None
    extracted_paragraph_count: int | None = None
    table_count: int | None = None
    extracted_table_count: int | None = None
    extracted_table_row_count: int | None = None
    image_resource_count: int | None = None
    detected_structures: list[str] | None = None
    extracted_structures: list[str] | None = None
    unsupported_structures: list[str] | None = None
    ocr_status: Literal["not_run", "completed", "failed", "not_applicable"] = "not_applicable"
    known_truncation: bool | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of this report."""
        return asdict(self)


class DocumentError(ValueError):
    """Raised when a document cannot be safely accepted for analysis."""

    def __init__(
        self,
        message: str,
        *,
        extraction_report: ExtractionReport | None = None,
    ) -> None:
        super().__init__(message)
        self.extraction_report = extraction_report


SUPPORTED_DOCUMENT_EXTENSIONS = (".txt", ".pdf", ".docx")


def validate_text(text: str, max_size_bytes: int) -> str:
    if not isinstance(text, str):
        raise DocumentError("Document content must be UTF-8 text.")
    if not text.strip():
        raise DocumentError("The document is empty. Add text before analyzing.")
    try:
        size_bytes = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise DocumentError("The document contains text that cannot be encoded as UTF-8.") from exc
    if size_bytes > max_size_bytes:
        max_size_mb = max_size_bytes / (1024 * 1024)
        raise DocumentError(
            f"The document exceeds the configured size limit of {max_size_mb:g} MB."
        )
    return text


def read_text_file(path: str | Path, max_size_bytes: int) -> str:
    file_path = Path(path)
    if file_path.suffix.lower() != ".txt":
        raise DocumentError("Only plain-text .txt files are supported.")
    if not file_path.is_file():
        raise DocumentError("The selected file does not exist or is not a regular file.")
    try:
        if file_path.stat().st_size > max_size_bytes:
            raise DocumentError("The document exceeds the configured size limit.")
        content = file_path.read_bytes()
    except OSError as exc:
        raise DocumentError("The selected file could not be read.") from exc
    return read_text_bytes(content, max_size_bytes)


def read_text_bytes(content: bytes, max_size_bytes: int) -> str:
    if len(content) > max_size_bytes:
        raise DocumentError("The document exceeds the configured size limit.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DocumentError("The file is not valid UTF-8 text.") from exc
    return validate_text(text, max_size_bytes)


def extract_document_text(
    content: bytes,
    filename: str,
    max_size_bytes: int,
) -> str:
    """Extract validated text from a supported upload without writing it to disk."""
    text, _ = extract_document_with_report(content, filename, max_size_bytes)
    return text


def extract_document_with_report(
    content: bytes,
    filename: str,
    max_size_bytes: int,
) -> tuple[str, ExtractionReport]:
    """Extract validated text and diagnostics from a supported upload."""
    extension = Path(filename).suffix.lower()
    report = ExtractionReport(
        original_filename=filename,
        file_format=extension.lstrip(".") or None,
        known_truncation=False,
        warnings=[],
    )
    if len(content) > max_size_bytes:
        raise DocumentError(
            "The document exceeds the configured size limit.",
            extraction_report=report,
        )
    if not content:
        report.total_extracted_characters = 0
        report.warnings.append("The uploaded file is empty.")
        raise DocumentError("The document is empty.", extraction_report=report)

    if extension == ".txt":
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DocumentError(
                "The file is not valid UTF-8 text.",
                extraction_report=report,
            ) from exc
        report.total_extracted_characters = len(text)
        report.image_resource_count = 0
    elif extension == ".pdf":
        report.ocr_status = "not_run"
        text, report = _extract_pdf_text(content, report)
    elif extension == ".docx":
        text, report = _extract_docx_text(content, report)
    else:
        supported = ", ".join(SUPPORTED_DOCUMENT_EXTENSIONS)
        report.warnings.append("The uploaded file format is not supported.")
        raise DocumentError(
            f"Unsupported document type. Supported formats: {supported}.",
            extraction_report=report,
        )

    try:
        validate_text(text, max_size_bytes)
    except DocumentError as exc:
        exc.extraction_report = report
        raise
    return text, report


def _exception_message(exc: Exception) -> str:
    return " ".join(str(exc).split()) or "No exception message was provided."


def _extract_pdf_text(
    content: bytes,
    report: ExtractionReport,
) -> tuple[str, ExtractionReport]:
    if content[:1024].find(b"%PDF-") < 0:
        report.warnings.append("The PDF signature could not be verified.")
        raise DocumentError(
            "The uploaded file does not have a valid PDF signature.",
            extraction_report=report,
        )
    try:
        reader = PdfReader(BytesIO(content), strict=False)
        if reader.is_encrypted:
            raise DocumentError(
                "Password-protected PDF files are not supported.",
                extraction_report=report,
            )
        total_pages = len(reader.pages)
    except DocumentError:
        raise
    except Exception as exc:
        report.warnings.append(
            f"PDF extraction failed ({type(exc).__name__}): {_exception_message(exc)}"
        )
        raise DocumentError(
            "The PDF is malformed or could not be read.",
            extraction_report=report,
        ) from exc

    page_texts: list[str] = []
    character_counts: list[int | None] = []
    failures: list[PageExtractionFailure] = []
    zero_text_pages: list[int] = []
    warnings = list(report.warnings or [])
    image_resource_count = 0
    image_resource_count_known = True
    for page_index in range(total_pages):
        page_number = page_index + 1
        try:
            page = reader.pages[page_index]
            page_text = page.extract_text() or ""
        except Exception as exc:
            message = _exception_message(exc)
            failures.append(PageExtractionFailure(page_number, type(exc).__name__, message))
            character_counts.append(None)
            page_texts.append("")
            warnings.append(
                f"PDF page {page_number} extraction failed ({type(exc).__name__}): {message}"
            )
            warnings.append(
                f"PDF page {page_number} image resource count unavailable because "
                "page extraction failed."
            )
            image_resource_count_known = False
            continue

        page_texts.append(page_text)
        character_counts.append(len(page_text))
        if not page_text.strip():
            zero_text_pages.append(page_number)
            warnings.append(f"PDF page {page_number} contains no selectable text.")

        try:
            image_resource_count += len(page.images)
        except Exception as exc:
            image_resource_count_known = False
            warnings.append(
                f"PDF page {page_number} image resource count unavailable "
                f"({type(exc).__name__}): {_exception_message(exc)}"
            )

    text = "\n\n".join(page.strip() for page in page_texts if page.strip())
    report = replace(
        report,
        total_pages=total_pages,
        processed_pages=total_pages - len(failures),
        failed_pages=failures,
        zero_text_pages=zero_text_pages,
        page_character_counts=character_counts,
        total_extracted_characters=sum(count for count in character_counts if count is not None),
        image_resource_count=(image_resource_count if image_resource_count_known else None),
        warnings=warnings,
    )
    if failures:
        raise DocumentError(
            "One or more PDF pages could not be extracted.",
            extraction_report=report,
        )
    if not text.strip():
        raise DocumentError(
            "No selectable text was found in this PDF. Scanned PDFs requiring OCR "
            "are not supported yet.",
            extraction_report=report,
        )
    return text, report


def _xml_value(element: BaseOxmlElement | None, tag: str) -> str | None:
    if element is None:
        return None
    child = element.find(qn(tag))
    return child.get(qn("w:val")) if child is not None else None


def _format_list_number(value: int, number_format: str) -> str | None:
    if number_format == "decimal":
        return str(value)
    if number_format == "decimalZero":
        return f"{value:02d}"
    if number_format in {"lowerLetter", "upperLetter"} and value > 0:
        letters = ""
        remaining = value
        while remaining:
            remaining, remainder = divmod(remaining - 1, 26)
            letters = chr(ord("a") + remainder) + letters
        return letters.upper() if number_format == "upperLetter" else letters
    if number_format in {"lowerRoman", "upperRoman"} and 0 < value < 4000:
        roman_values = (
            (1000, "M"),
            (900, "CM"),
            (500, "D"),
            (400, "CD"),
            (100, "C"),
            (90, "XC"),
            (50, "L"),
            (40, "XL"),
            (10, "X"),
            (9, "IX"),
            (5, "V"),
            (4, "IV"),
            (1, "I"),
        )
        result = ""
        for amount, numeral in roman_values:
            count, value = divmod(value, amount)
            result += numeral * count
        return result.lower() if number_format == "lowerRoman" else result
    return None


class _DocxListLabels:
    def __init__(self, document: DocumentObject) -> None:
        self._numbering = document.part.numbering_part.element
        self._counters: dict[str, dict[int, int]] = {}

    def _paragraph_numbering(
        self,
        paragraph: Paragraph,
    ) -> tuple[str | None, int | None, str | None, bool]:
        style = paragraph.style
        style_names: list[str] = []
        style_num_ids: list[str] = []
        style_levels: list[int] = []
        visited_styles: set[int] = set()
        while style is not None and id(style) not in visited_styles:
            visited_styles.add(id(style))
            style_names.append(style.name.casefold())
            style_ppr = style._element.pPr
            num_pr = style_ppr.find(qn("w:numPr")) if style_ppr is not None else None
            style_num_id = _xml_value(num_pr, "w:numId")
            style_level = _xml_value(num_pr, "w:ilvl")
            if style_num_id is not None:
                style_num_ids.append(style_num_id)
            if style_level is not None:
                style_levels.append(int(style_level))
            style = style.base_style

        ppr = paragraph._p.pPr
        direct_num_pr = ppr.numPr if ppr is not None else None
        direct_num_id = _xml_value(direct_num_pr, "w:numId")
        if direct_num_id == "0":
            return None, None, None, False

        num_id = direct_num_id or next(iter(style_num_ids), None)
        level_text = _xml_value(direct_num_pr, "w:ilvl")
        level = int(level_text) if level_text is not None else next(iter(style_levels), 0)
        list_style_name = next(
            (name for name in style_names if name.startswith("list ")),
            None,
        )
        if num_id is None and list_style_name is None:
            return None, None, None, False

        if list_style_name is not None:
            kind = "bulleted lists" if "bullet" in list_style_name else "numbered lists"
        else:
            kind = None
        return num_id, level, kind, True

    def _level_definition(
        self,
        num_id: str,
        level: int,
    ) -> tuple[BaseOxmlElement | None, str | None]:
        number = next(
            (
                item
                for item in self._numbering.findall(qn("w:num"))
                if item.get(qn("w:numId")) == num_id
            ),
            None,
        )
        if number is None:
            return None, None
        abstract_id = _xml_value(number, "w:abstractNumId")
        abstract = next(
            (
                item
                for item in self._numbering.findall(qn("w:abstractNum"))
                if item.get(qn("w:abstractNumId")) == abstract_id
            ),
            None,
        )
        override = next(
            (
                item
                for item in number.findall(qn("w:lvlOverride"))
                if item.get(qn("w:ilvl")) == str(level)
            ),
            None,
        )
        level_override = override.find(qn("w:lvl")) if override is not None else None
        abstract_level = (
            next(
                (
                    item
                    for item in abstract.findall(qn("w:lvl"))
                    if item.get(qn("w:ilvl")) == str(level)
                ),
                None,
            )
            if abstract is not None
            else None
        )
        level_definition = abstract_level
        if level_override is not None:
            level_definition = (
                deepcopy(abstract_level) if abstract_level is not None else deepcopy(level_override)
            )
            if abstract_level is not None:
                for override_child in level_override:
                    inherited_child = level_definition.find(override_child.tag)
                    if inherited_child is not None:
                        level_definition.replace(
                            inherited_child,
                            deepcopy(override_child),
                        )
                    else:
                        level_definition.append(deepcopy(override_child))
        start_override = _xml_value(override, "w:startOverride")
        return level_definition, start_override

    def label_for(
        self,
        paragraph: Paragraph,
    ) -> tuple[str | None, str | None, bool]:
        num_id, level, kind, detected = self._paragraph_numbering(paragraph)
        if not detected:
            return None, None, False
        if num_id is None or level is None:
            return kind or "numbered or bulleted lists", None, True

        level_definition, start_override = self._level_definition(num_id, level)
        if level_definition is None:
            return kind or "numbered or bulleted lists", None, True
        number_format = _xml_value(level_definition, "w:numFmt")
        level_text = _xml_value(level_definition, "w:lvlText")
        if number_format is None or level_text is None:
            return kind or "numbered or bulleted lists", None, True

        kind = "bulleted lists" if number_format == "bullet" else "numbered lists"
        if (
            level_definition.find(qn("w:lvlRestart")) is not None
            or level_definition.find(qn("w:isLgl")) is not None
        ):
            return kind, None, True
        if number_format == "bullet":
            font_element = level_definition.find(qn("w:rPr"))
            fonts = font_element.find(qn("w:rFonts")) if font_element is not None else None
            declared_fonts = (
                [
                    fonts.get(qn(f"w:{font_attribute}"), "").casefold()
                    for font_attribute in ("ascii", "hAnsi")
                    if fonts.get(qn(f"w:{font_attribute}"))
                ]
                if fonts is not None
                else []
            )
            symbol_font = bool(declared_fonts) and all(
                font_name == "symbol" for font_name in declared_fonts
            )
            if level_text == "\uf0b7" and symbol_font:
                return kind, "•", False
            if level_text and not re.search(r"%[1-9]", level_text):
                if all(
                    character.isprintable() and not "\ue000" <= character <= "\uf8ff"
                    for character in level_text
                ):
                    return kind, level_text, False
            return kind, None, True
        if number_format == "none":
            return kind, "", False

        counters = self._counters.setdefault(num_id, {})
        try:
            start = int(start_override or _xml_value(level_definition, "w:start") or "1")
        except ValueError:
            return kind, None, True
        counters[level] = counters.get(level, start - 1) + 1
        for deeper_level in tuple(counters):
            if deeper_level > level:
                del counters[deeper_level]

        def substitute(match: re.Match[str]) -> str:
            referenced_level = int(match.group(1)) - 1
            count = counters.get(referenced_level)
            if count is None:
                raise ValueError("A parent list level has no known counter.")
            if referenced_level == level:
                referenced_definition = level_definition
            else:
                referenced_definition, _ = self._level_definition(
                    num_id,
                    referenced_level,
                )
            referenced_format = _xml_value(referenced_definition, "w:numFmt")
            if referenced_format is None:
                raise ValueError("The list level format is unavailable.")
            formatted = _format_list_number(count, referenced_format)
            if formatted is None:
                raise ValueError("The list numbering format is unsupported.")
            return formatted

        try:
            label = re.sub(r"%([1-9])", substitute, level_text)
        except ValueError:
            return kind, None, True
        if "%" in label:
            return kind, None, True
        return kind, label, False


def _count_docx_image_relationships(document: DocumentObject) -> int:
    """Count DOCX image relationships, not unique media files or drawing occurrences."""
    return sum(
        1
        for part in document.part.package.parts
        for relationship in part.rels.values()
        if relationship.reltype == RT.IMAGE
    )


def _collect_docx_story_parts(
    document: DocumentObject,
    story_kind: Literal["header", "footer"],
) -> list[tuple[str, _Header | _Footer]]:
    stories_by_part_name: dict[str, tuple[list[str], _Header | _Footer]] = {}
    for section_number, section in enumerate(document.sections, start=1):
        if story_kind == "header":
            section_parts = [("default header", section.header)]
        else:
            section_parts = [("default footer", section.footer)]
        if section.different_first_page_header_footer:
            if story_kind == "header":
                section_parts.append(("first-page header", section.first_page_header))
            else:
                section_parts.append(("first-page footer", section.first_page_footer))
        if document.settings.odd_and_even_pages_header_footer:
            if story_kind == "header":
                section_parts.append(("even-page header", section.even_page_header))
            else:
                section_parts.append(("even-page footer", section.even_page_footer))
        for part_label, part in section_parts:
            part_name = str(part.part.partname)
            if not any((element.text or "").strip() for element in part._element.iter(qn("w:t"))):
                continue
            occurrence = f"{part_label}, section {section_number}"
            if part_name in stories_by_part_name:
                stories_by_part_name[part_name][0].append(occurrence)
            else:
                stories_by_part_name[part_name] = ([occurrence], part)
    return [("; ".join(occurrences), part) for occurrences, part in stories_by_part_name.values()]


@dataclass
class _DocxExtractionStats:
    extracted_paragraph_count: int = 0
    extracted_table_count: int = 0
    extracted_table_row_count: int = 0
    detected_list_types: set[str] = field(default_factory=set)
    extracted_list_types: set[str] = field(default_factory=set)
    unsupported_list_types: set[str] = field(default_factory=set)


def _render_docx_blocks(
    container: DocumentObject | _Cell | _Header | _Footer,
    numbering: _DocxListLabels,
    stats: _DocxExtractionStats,
    table_number: list[int],
    *,
    indent: int = 0,
) -> str:
    lines: list[str] = []
    for block in container.iter_inner_content():
        if isinstance(block, Paragraph):
            paragraph_text = block.text.strip()
            list_kind, label, unresolved = numbering.label_for(block)
            if list_kind is not None:
                stats.detected_list_types.add(list_kind)
            if not paragraph_text:
                continue
            if list_kind is not None:
                if unresolved:
                    stats.unsupported_list_types.add(list_kind)
                elif label is not None:
                    stats.extracted_list_types.add(list_kind)
                    if label:
                        paragraph_text = f"{label} {paragraph_text}"
            stats.extracted_paragraph_count += 1
            lines.append(f"{' ' * indent}{paragraph_text}")
        elif isinstance(block, Table):
            lines.append(
                _render_docx_table(
                    block,
                    numbering,
                    stats,
                    table_number,
                    indent=indent,
                )
            )
    return "\n".join(lines)


def _render_docx_table(
    table: Table,
    numbering: _DocxListLabels,
    stats: _DocxExtractionStats,
    table_number: list[int],
    *,
    indent: int,
) -> str:
    table_number[0] += 1
    current_table_number = table_number[0]
    stats.extracted_table_count += 1
    lines = [f"{' ' * indent}[Table {current_table_number}]"]
    for row_number, row in enumerate(table.rows, start=1):
        stats.extracted_table_row_count += 1
        lines.append(f"{' ' * (indent + 2)}Row {row_number}:")
        row_properties = row._tr.trPr
        grid_before = int(_xml_value(row_properties, "w:gridBefore") or "0")
        for column_number in range(1, grid_before + 1):
            lines.append(f"{' ' * (indent + 4)}Cell {column_number}: [Empty grid column]")
        column_number = grid_before + 1
        for cell_xml in row._tr.tc_lst:
            cell = _Cell(cell_xml, table)
            cell_indent = indent + 4
            grid_span = cell.grid_span
            span_note = f" (spans {grid_span} columns)" if grid_span > 1 else ""
            lines.append(f"{' ' * cell_indent}Cell {column_number}{span_note}:")

            cell_text = _render_docx_blocks(
                cell,
                numbering,
                stats,
                table_number,
                indent=cell_indent + 2,
            )
            tc_pr = cell._tc.tcPr
            vertical_merge = tc_pr.find(qn("w:vMerge")) if tc_pr is not None else None
            is_vertical_continuation = (
                vertical_merge is not None
                and vertical_merge.get(qn("w:val"), "continue") == "continue"
            )
            if is_vertical_continuation:
                lines.append(f"{' ' * (cell_indent + 2)}[Merged cell continuation]")
            if cell_text:
                lines.extend(cell_text.splitlines())
            elif not is_vertical_continuation:
                lines.append(f"{' ' * (cell_indent + 2)}[Empty]")
            column_number += grid_span
        grid_after = int(_xml_value(row_properties, "w:gridAfter") or "0")
        for _ in range(grid_after):
            lines.append(f"{' ' * (indent + 4)}Cell {column_number}: [Empty grid column]")
            column_number += 1
    return "\n".join(lines)


_UNSUPPORTED_DOCX_XML_STRUCTURES = {
    "txbxContent": "text boxes",
    "footnoteReference": "footnotes",
    "endnoteReference": "endnotes",
    "commentReference": "comments",
    "ins": "tracked changes",
    "del": "tracked changes",
    "sdt": "content controls",
}


def _find_unsupported_docx_structures(
    elements: list[BaseOxmlElement],
) -> set[str]:
    unsupported: set[str] = set()
    for root in elements:
        for element in root.iter():
            local_name = element.tag.rsplit("}", 1)[-1]
            structure = _UNSUPPORTED_DOCX_XML_STRUCTURES.get(local_name)
            if structure is not None:
                unsupported.add(structure)
    return unsupported


def _extract_docx_text(
    content: bytes,
    report: ExtractionReport,
) -> tuple[str, ExtractionReport]:
    try:
        if not is_zipfile(BytesIO(content)):
            report.warnings.append("The DOCX package is not a valid ZIP archive.")
            raise DocumentError(
                "The uploaded file is not a valid DOCX document.",
                extraction_report=report,
            )
        with BytesIO(content) as stream:
            document = Document(stream)
        body = document.element.body
        headers = _collect_docx_story_parts(document, "header")
        footers = _collect_docx_story_parts(document, "footer")
        story_roots = [
            body,
            *(part._element for _, part in headers),
            *(part._element for _, part in footers),
        ]
        paragraph_count = sum(sum(1 for _ in root.iter(qn("w:p"))) for root in story_roots)
        table_count = sum(sum(1 for _ in root.iter(qn("w:tbl"))) for root in story_roots)
        unsupported_structures = _find_unsupported_docx_structures(story_roots)
        warnings = list(report.warnings or [])
        stats = _DocxExtractionStats()
        numbering = _DocxListLabels(document)
        table_number = [0]
        sections: list[str] = []
        body_text = _render_docx_blocks(
            document,
            numbering,
            stats,
            table_number,
        )
        if body_text:
            sections.append(f"[Document body]\n{body_text}")

        section_story_text: list[str] = []
        extracted_headers = False
        extracted_footers = False
        for label, part in headers:
            header_text = _render_docx_blocks(
                part,
                numbering,
                stats,
                table_number,
                indent=2,
            )
            if header_text:
                section_story_text.append(f"[Header: {label}]\n{header_text}")
                extracted_headers = True
        for label, part in footers:
            footer_text = _render_docx_blocks(
                part,
                numbering,
                stats,
                table_number,
                indent=2,
            )
            if footer_text:
                section_story_text.append(f"[Footer: {label}]\n{footer_text}")
                extracted_footers = True
        if section_story_text:
            sections.append(
                "[Section-specific headers and footers; not interleaved "
                "with body reading order]\n" + "\n".join(section_story_text)
            )
        text = "\n".join(sections)
        try:
            image_resource_count = _count_docx_image_relationships(document)
        except Exception as exc:
            image_resource_count = None
            warnings.append(
                f"DOCX image relationship count unavailable ({type(exc).__name__}): "
                f"{_exception_message(exc)}"
            )
        if image_resource_count:
            warnings.append(
                "Embedded image relationships were detected but their content was not extracted."
            )
            unsupported_structures.add("embedded image content")
        for structure in sorted(unsupported_structures):
            warnings.append(f"Unsupported DOCX structure detected and not extracted: {structure}.")
        if stats.unsupported_list_types:
            warnings.append(
                "Some numbered or bulleted list labels could not be determined and were omitted."
            )

        unsupported_structures.update(
            f"{list_type[:-1]} labels" for list_type in stats.unsupported_list_types
        )
        detected_structures: set[str] = set(unsupported_structures)
        extracted_structures: set[str] = set()
        if paragraph_count:
            detected_structures.add("paragraphs")
        if stats.extracted_paragraph_count:
            extracted_structures.add("paragraph text")
        if table_count:
            detected_structures.add("tables")
        if stats.extracted_table_count:
            extracted_structures.add("tables")
        if headers:
            detected_structures.add("headers")
        if extracted_headers:
            extracted_structures.add("header text")
        if footers:
            detected_structures.add("footers")
        if extracted_footers:
            extracted_structures.add("footer text")
        detected_structures.update(stats.detected_list_types)
        extracted_structures.update(
            f"{list_type[:-1]} labels" for list_type in stats.extracted_list_types
        )
        if image_resource_count:
            detected_structures.add("embedded images")

        report = replace(
            report,
            paragraph_count=paragraph_count,
            extracted_paragraph_count=stats.extracted_paragraph_count,
            table_count=table_count,
            extracted_table_count=stats.extracted_table_count,
            extracted_table_row_count=stats.extracted_table_row_count,
            image_resource_count=image_resource_count,
            total_extracted_characters=len(text),
            detected_structures=sorted(detected_structures),
            extracted_structures=sorted(extracted_structures),
            unsupported_structures=sorted(unsupported_structures),
            warnings=warnings,
        )
    except DocumentError as exc:
        if exc.extraction_report is None:
            exc.extraction_report = report
        raise
    except Exception as exc:
        report.warnings.append(
            f"DOCX extraction failed ({type(exc).__name__}): {_exception_message(exc)}"
        )
        raise DocumentError(
            "The DOCX file is malformed or could not be read.",
            extraction_report=report,
        ) from exc
    if not text.strip():
        report.warnings.append("No text was extracted from this DOCX.")
        raise DocumentError(
            "The document is empty. Add text before analyzing.",
            extraction_report=report,
        )
    return text, report
