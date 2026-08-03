import csv
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

from app.schemas.products import (
    ArtifactDescriptor,
    ManifestFile,
    ProductContent,
    ProductManifest,
    ProductSpecification,
)

MIME_TYPES = {
    ".csv": "text/csv",
    ".json": "application/json",
    ".md": "text/markdown",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_product_content(
    specification: ProductSpecification, content: ProductContent
) -> None:
    expected_columns = [
        column.name for column in specification.spreadsheet_spec.columns
    ]
    if specification.spreadsheet_spec.include_sample_row:
        if set(content.tracker_sample_row) != set(expected_columns):
            raise ValueError("Tracker sample row must match all specified columns")
    elif content.tracker_sample_row:
        raise ValueError(
            "Tracker content must be empty when no sample row is requested"
        )

    expected_checklist = [
        section.heading for section in specification.checklist_spec.sections
    ]
    actual_checklist = [section.heading for section in content.checklist_sections]
    if actual_checklist != expected_checklist:
        raise ValueError("Checklist content sections must match the specification")

    expected_guide = [section.heading for section in specification.guide_spec.sections]
    actual_guide = [section.heading for section in content.guide_sections]
    if actual_guide != expected_guide:
        raise ValueError("Guide content sections must match the specification")

    listing = content.listing
    if len(listing.title) > specification.listing_spec.title_max_length:
        raise ValueError("Listing title exceeds the specified maximum length")
    if len(listing.tags) != specification.listing_spec.tag_count:
        raise ValueError("Listing tag count does not match the specification")
    if len({tag.casefold() for tag in listing.tags}) != len(listing.tags):
        raise ValueError("Listing tags must be unique")


class ProductPackageService:
    def __init__(self, artifacts_root: Path) -> None:
        self.artifacts_root = artifacts_root

    def generate(
        self,
        *,
        workflow_id: str,
        task_id: str,
        specification: ProductSpecification,
        content: ProductContent,
        generated_at: datetime,
        prompt_versions: dict[str, str],
        model: str,
        version: int = 1,
    ) -> tuple[list[ArtifactDescriptor], ProductManifest]:
        validate_product_content(specification, content)
        safe_workflow_id = _safe_component(workflow_id)
        workflow_dir = self.artifacts_root / safe_workflow_id
        product_root = workflow_dir / "product"
        output_dir = product_root / f"v{version}"
        if output_dir.exists():
            raise FileExistsError(f"Product output already exists: {output_dir}")
        product_root.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix=".product-", dir=product_root))
        try:
            generated_files = self._write_content_files(
                temp_dir, specification, content
            )
            manifest = self._write_manifest(
                temp_dir=temp_dir,
                workflow_id=workflow_id,
                specification=specification,
                generated_files=generated_files,
                generated_at=generated_at,
                prompt_versions=prompt_versions,
                model=model,
                version=version,
            )
            archive_path = temp_dir / "product-package.zip"
            _write_deterministic_zip(
                archive_path,
                [*generated_files, temp_dir / "manifest.json"],
                generated_at,
            )
            temp_dir.replace(output_dir)
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

        descriptors = [
            self._descriptor(
                workflow_id=workflow_id,
                task_id=task_id,
                path=path,
                artifact_type=artifact_type,
                version=version,
            )
            for path, artifact_type in [
                *[
                    (
                        output_dir / file.name,
                        _artifact_type_for_filename(specification, file.name),
                    )
                    for file in generated_files
                ],
                (output_dir / "manifest.json", "manifest"),
                (output_dir / "product-package.zip", "archive"),
            ]
        ]
        return descriptors, manifest

    def _write_content_files(
        self,
        output_dir: Path,
        specification: ProductSpecification,
        content: ProductContent,
    ) -> list[Path]:
        paths: dict[str, Path] = {
            file.artifact_type: output_dir / file.filename
            for file in specification.files
        }
        _write_tracker_csv(paths["tracker"], specification, content)
        _write_checklist_pdf(paths["checklist"], specification, content)
        _write_guide_pdf(paths["guide"], specification, content)
        _write_listing_markdown(paths["listing"], content)
        return [paths[kind] for kind in ("tracker", "checklist", "guide", "listing")]

    def _write_manifest(
        self,
        *,
        temp_dir: Path,
        workflow_id: str,
        specification: ProductSpecification,
        generated_files: list[Path],
        generated_at: datetime,
        prompt_versions: dict[str, str],
        model: str,
        version: int,
    ) -> ProductManifest:
        manifest = ProductManifest(
            product_name=specification.product_name,
            product_version=version,
            workflow_id=workflow_id,
            included_files=[
                ManifestFile(
                    filename=path.name,
                    artifact_type=_artifact_type_for_filename(specification, path.name),
                    mime_type=MIME_TYPES[path.suffix.lower()],
                    size_bytes=path.stat().st_size,
                    checksum=sha256_file(path),
                )
                for path in generated_files
            ],
            generated_timestamp=generated_at,
            prompt_versions=prompt_versions,
            model_information={"provider": "openai", "model": model},
        )
        (temp_dir / "manifest.json").write_text(
            json.dumps(
                manifest.model_dump(mode="json"),
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return manifest

    def _descriptor(
        self,
        *,
        workflow_id: str,
        task_id: str,
        path: Path,
        artifact_type: str,
        version: int,
    ) -> ArtifactDescriptor:
        relative_path = path.relative_to(self.artifacts_root).as_posix()
        return ArtifactDescriptor(
            artifact_type=artifact_type,
            filename=path.name,
            relative_path=relative_path,
            mime_type=MIME_TYPES[path.suffix.lower()],
            size_bytes=path.stat().st_size,
            checksum=sha256_file(path),
            version=version,
            metadata_json={
                "workflow_id": workflow_id,
                "task_id": task_id,
            },
        )


def _write_tracker_csv(
    path: Path, specification: ProductSpecification, content: ProductContent
) -> None:
    columns = [column.name for column in specification.spreadsheet_spec.columns]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="raise")
        writer.writeheader()
        if specification.spreadsheet_spec.include_sample_row:
            writer.writerow(content.tracker_sample_row)


def _write_checklist_pdf(
    path: Path, specification: ProductSpecification, content: ProductContent
) -> None:
    styles = _pdf_styles()
    story: list[Any] = [
        Paragraph(_clean(specification.checklist_spec.title), styles["Title"]),
        Spacer(1, 0.18 * inch),
        Paragraph(_clean(content.checklist_introduction), styles["BodyText"]),
        Spacer(1, 0.18 * inch),
    ]
    for section in content.checklist_sections:
        story.extend(
            [
                Paragraph(_clean(section.heading), styles["Heading2"]),
                ListFlowable(
                    [
                        ListItem(Paragraph(f"[ ] {_clean(item)}", styles["BodyText"]))
                        for item in section.items
                    ],
                    bulletType="bullet",
                    leftIndent=18,
                ),
                Spacer(1, 0.12 * inch),
            ]
        )
    _build_pdf(path, specification.checklist_spec.title, story)


def _write_guide_pdf(
    path: Path, specification: ProductSpecification, content: ProductContent
) -> None:
    styles = _pdf_styles()
    story: list[Any] = [
        Paragraph(_clean(specification.guide_spec.title), styles["Title"]),
        Spacer(1, 0.18 * inch),
        Paragraph(_clean(content.guide_introduction), styles["BodyText"]),
    ]
    for index, section in enumerate(content.guide_sections):
        if index and index % 3 == 0:
            story.append(PageBreak())
        story.extend(
            [
                Spacer(1, 0.16 * inch),
                Paragraph(_clean(section.heading), styles["Heading2"]),
                *[
                    Paragraph(_clean(paragraph), styles["BodyText"])
                    for paragraph in section.paragraphs
                ],
            ]
        )
    _build_pdf(path, specification.guide_spec.title, story)


def _build_pdf(path: Path, title: str, story: list[Any]) -> None:
    document = SimpleDocTemplate(
        str(path),
        pagesize=LETTER,
        rightMargin=0.7 * inch,
        leftMargin=0.7 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.65 * inch,
        title=_clean(title),
        author="Project Forge",
    )
    canvas_maker: Callable[..., canvas.Canvas] = partial(canvas.Canvas, invariant=1)
    document.build(
        story,
        onFirstPage=_draw_page_number,
        onLaterPages=_draw_page_number,
        canvasmaker=canvas_maker,
    )
    _normalize_pdf_id(path)


def _normalize_pdf_id(path: Path) -> None:
    """Normalize volatile PDF metadata and derive a stable document ID."""
    data = path.read_bytes()
    pdf_date = b"D:20000101000000+00'00'"
    data = re.sub(
        rb"/CreationDate \(D:[^)]+\)",
        b"/CreationDate (" + pdf_date + b")",
        data,
    )
    data = re.sub(rb"/ModDate \(D:[^)]+\)", b"/ModDate (" + pdf_date + b")", data)
    pattern = re.compile(rb"/ID\s*\n\[<[0-9a-fA-F]{32}><[0-9a-fA-F]{32}>\]")
    placeholder = b"/ID \n[<00000000000000000000000000000000>"
    placeholder += b"<00000000000000000000000000000000>]"
    normalized, count = pattern.subn(placeholder, data, count=1)
    if count != 1:
        raise ValueError("Generated PDF does not contain a normalizable document ID")
    deterministic_id = hashlib.sha256(normalized).hexdigest()[:32].encode("ascii")
    replacement = b"/ID \n[<" + deterministic_id + b"><" + deterministic_id + b">]"
    path.write_bytes(pattern.sub(replacement, data, count=1))


def _draw_page_number(pdf_canvas: canvas.Canvas, document: Any) -> None:
    pdf_canvas.saveState()
    pdf_canvas.setFont("Helvetica", 8)
    pdf_canvas.setFillColor(colors.HexColor("#64748B"))
    pdf_canvas.drawCentredString(
        LETTER[0] / 2,
        0.35 * inch,
        f"Page {document.page}",
    )
    pdf_canvas.restoreState()


def _pdf_styles() -> Any:
    styles = getSampleStyleSheet()
    styles["Title"].fontName = "Helvetica-Bold"
    styles["Title"].fontSize = 22
    styles["Title"].leading = 27
    styles["Title"].textColor = colors.HexColor("#17324D")
    styles["Title"].alignment = TA_CENTER
    styles["Heading2"].fontName = "Helvetica-Bold"
    styles["Heading2"].fontSize = 14
    styles["Heading2"].leading = 18
    styles["Heading2"].textColor = colors.HexColor("#0F766E")
    styles["BodyText"].fontName = "Helvetica"
    styles["BodyText"].fontSize = 10.5
    styles["BodyText"].leading = 15
    styles["BodyText"].spaceAfter = 8
    return styles


def _write_listing_markdown(path: Path, content: ProductContent) -> None:
    listing = content.listing
    lines = [
        f"# {_clean(listing.title)}",
        "",
        _clean(listing.description),
        "",
        "## Features",
        "",
        *[f"- {_clean(item)}" for item in listing.feature_bullets],
        "",
        f"Suggested price: ${listing.suggested_price:.2f}",
        "",
        "Tags: " + ", ".join(_clean(tag) for tag in listing.tags),
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_deterministic_zip(
    archive_path: Path, files: list[Path], generated_at: datetime
) -> None:
    timestamp = generated_at.astimezone(UTC)
    zip_year = max(1980, timestamp.year)
    date_time = (
        zip_year,
        timestamp.month,
        timestamp.day,
        timestamp.hour,
        timestamp.minute,
        timestamp.second,
    )
    with zipfile.ZipFile(
        archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for path in sorted(files, key=lambda item: item.name):
            info = zipfile.ZipInfo(path.name, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())


def _artifact_type_for_filename(
    specification: ProductSpecification, filename: str
) -> str:
    for file in specification.files:
        if file.filename == filename:
            return file.artifact_type
    raise ValueError(
        f"Filename is not declared in the product specification: {filename}"
    )


def _safe_component(value: str) -> str:
    allowed = frozenset(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
    )
    if not value or value in {".", ".."} or any(char not in allowed for char in value):
        raise ValueError("Unsafe path component")
    return value


def _clean(value: str) -> str:
    return value.replace("\u2010", "-").replace("\u2011", "-").replace("\u2013", "-")
