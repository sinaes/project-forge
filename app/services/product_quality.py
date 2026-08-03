import csv
import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from pypdf import PdfReader

from app.schemas.products import (
    ArtifactDescriptor,
    ProductManifest,
    ProductSpecification,
)
from app.schemas.quality import (
    ProductQualityReview,
    ProductValidationReport,
    QualityGateResult,
    ValidationCheck,
)
from app.services.product_package import sha256_file


class ProductPackageValidator:
    def __init__(self, artifacts_root: Path, max_file_size_bytes: int) -> None:
        self.artifacts_root = artifacts_root.resolve()
        self.max_file_size_bytes = max_file_size_bytes

    def validate(
        self,
        *,
        workflow_id: str,
        version: int,
        specification: ProductSpecification,
    ) -> ProductValidationReport:
        product_dir = self._product_dir(workflow_id, version)
        expected_product_files = [file.filename for file in specification.files]
        expected_all = {*expected_product_files, "manifest.json", "product-package.zip"}
        checks = [
            self._check_required_files(product_dir, expected_all),
            self._check_safe_filenames(product_dir, expected_all),
            self._check_file_sizes(product_dir, expected_all),
            self._check_pdfs(product_dir, specification),
            self._check_csv(product_dir, specification),
            self._check_manifest(
                product_dir,
                workflow_id,
                version,
                specification,
            ),
            self._check_archive(product_dir, expected_product_files),
        ]
        issues = [
            check.details for check in checks if not check.passed and check.critical
        ]
        return ProductValidationReport(
            product_version=version,
            passed=all(check.passed for check in checks),
            checks=checks,
            critical_issues=issues,
        )

    def _product_dir(self, workflow_id: str, version: int) -> Path:
        if not _safe_component(workflow_id):
            raise ValueError("Unsafe workflow ID")
        path = (self.artifacts_root / workflow_id / "product" / f"v{version}").resolve()
        if self.artifacts_root not in path.parents:
            raise ValueError("Product path escapes the artifact root")
        return path

    def _check_required_files(
        self, product_dir: Path, expected: set[str]
    ) -> ValidationCheck:
        if not product_dir.is_dir():
            return _failed(
                "required_files", f"Product directory is missing: {product_dir}"
            )
        actual = {path.name for path in product_dir.iterdir() if path.is_file()}
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        if missing or unexpected:
            return _failed(
                "required_files",
                f"Missing files: {missing}; unexpected files: {unexpected}",
            )
        return _passed("required_files", "All required files exist")

    def _check_safe_filenames(
        self, product_dir: Path, expected: set[str]
    ) -> ValidationCheck:
        unsafe = sorted(name for name in expected if not _safe_filename(name))
        if product_dir.is_dir():
            unsafe.extend(
                path.name
                for path in product_dir.iterdir()
                if not _safe_filename(path.name)
            )
        if unsafe:
            return _failed("safe_filenames", f"Unsafe filenames: {sorted(set(unsafe))}")
        return _passed("safe_filenames", "All filenames are safe basenames")

    def _check_file_sizes(
        self, product_dir: Path, expected: set[str]
    ) -> ValidationCheck:
        invalid: list[str] = []
        for name in sorted(expected):
            path = product_dir / name
            if not path.is_file():
                invalid.append(f"{name}: missing")
                continue
            size = path.stat().st_size
            if size == 0 or size > self.max_file_size_bytes:
                invalid.append(f"{name}: {size} bytes")
        if invalid:
            return _failed("file_sizes", f"Invalid file sizes: {invalid}")
        return _passed(
            "file_sizes",
            f"Every file is between 1 and {self.max_file_size_bytes} bytes",
        )

    def _check_pdfs(
        self, product_dir: Path, specification: ProductSpecification
    ) -> ValidationCheck:
        problems: list[str] = []
        for file in specification.files:
            if file.artifact_type not in {"checklist", "guide"}:
                continue
            path = product_dir / file.filename
            try:
                reader = PdfReader(path)
                if reader.is_encrypted or not reader.pages:
                    problems.append(f"{file.filename}: encrypted or has no pages")
            except Exception as exc:
                problems.append(f"{file.filename}: {type(exc).__name__}: {exc}")
        if problems:
            return _failed("pdf_files", f"Invalid PDFs: {problems}")
        return _passed("pdf_files", "Every PDF opens and contains at least one page")

    def _check_csv(
        self, product_dir: Path, specification: ProductSpecification
    ) -> ValidationCheck:
        tracker = next(
            file for file in specification.files if file.artifact_type == "tracker"
        )
        path = product_dir / tracker.filename
        expected = [column.name for column in specification.spreadsheet_spec.columns]
        try:
            with path.open(newline="", encoding="utf-8") as stream:
                reader = csv.DictReader(stream)
                actual = reader.fieldnames
                list(reader)
        except Exception as exc:
            return _failed(
                "spreadsheet",
                f"Tracker cannot be opened: {type(exc).__name__}: {exc}",
            )
        if actual != expected:
            return _failed(
                "spreadsheet",
                f"Tracker columns {actual} do not match expected columns {expected}",
            )
        return _passed("spreadsheet", "Tracker opens with the expected columns")

    def _check_manifest(
        self,
        product_dir: Path,
        workflow_id: str,
        version: int,
        specification: ProductSpecification,
    ) -> ValidationCheck:
        try:
            manifest = ProductManifest.model_validate_json(
                (product_dir / "manifest.json").read_text(encoding="utf-8")
            )
        except Exception as exc:
            return _failed(
                "manifest",
                f"Manifest cannot be opened: {type(exc).__name__}: {exc}",
            )
        errors: list[str] = []
        if manifest.workflow_id != workflow_id:
            errors.append("workflow ID mismatch")
        if manifest.product_version != version:
            errors.append("product version mismatch")
        if manifest.product_name != specification.product_name:
            errors.append("product name mismatch")
        expected = {file.filename: file.artifact_type for file in specification.files}
        actual = {file.filename: file for file in manifest.included_files}
        if set(actual) != set(expected):
            errors.append("included filenames mismatch")
        for filename, artifact_type in expected.items():
            item = actual.get(filename)
            path = product_dir / filename
            if item is None or not path.is_file():
                continue
            if item.artifact_type != artifact_type:
                errors.append(f"{filename} artifact type mismatch")
            if item.size_bytes != path.stat().st_size:
                errors.append(f"{filename} size mismatch")
            if item.checksum != sha256_file(path):
                errors.append(f"{filename} checksum mismatch")
        if errors:
            return _failed("manifest", f"Manifest errors: {errors}")
        return _passed("manifest", "Manifest metadata and checksums match the files")

    def _check_archive(
        self, product_dir: Path, product_filenames: list[str]
    ) -> ValidationCheck:
        archive_path = product_dir / "product-package.zip"
        expected = sorted([*product_filenames, "manifest.json"])
        try:
            with zipfile.ZipFile(archive_path) as archive:
                names = archive.namelist()
                unsafe = [name for name in names if not _safe_archive_name(name)]
                corrupt = archive.testzip()
                mismatches = [
                    name
                    for name in names
                    if _safe_archive_name(name)
                    and (product_dir / name).is_file()
                    and hashlib.sha256(archive.read(name)).digest()
                    != hashlib.sha256((product_dir / name).read_bytes()).digest()
                ]
        except Exception as exc:
            return _failed(
                "archive",
                f"ZIP cannot be opened: {type(exc).__name__}: {exc}",
            )
        if sorted(names) != expected or unsafe or corrupt or mismatches:
            return _failed(
                "archive",
                "ZIP mismatch: "
                f"names={names}, unsafe={unsafe}, corrupt={corrupt}, "
                f"content_mismatches={mismatches}",
            )
        return _passed("archive", "ZIP opens and exactly matches the source package")


class ProductApprovalService:
    def __init__(self, artifacts_root: Path) -> None:
        self.artifacts_root = artifacts_root

    def approve(
        self,
        *,
        workflow_id: str,
        task_id: str,
        version: int,
        review: ProductQualityReview,
    ) -> list[ArtifactDescriptor]:
        if not _safe_component(workflow_id):
            raise ValueError("Unsafe workflow ID")
        product_root = self.artifacts_root / workflow_id / "product"
        source = product_root / f"v{version}"
        destination = product_root / "approved"
        if destination.exists():
            raise FileExistsError(f"Approved package already exists: {destination}")
        if not source.is_dir():
            raise FileNotFoundError(f"Product version is unavailable: {source}")
        product_root.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".approved-", dir=product_root))
        try:
            for filename in ("manifest.json", "product-package.zip"):
                shutil.copyfile(source / filename, temporary / filename)
            temporary.replace(destination)
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return [
            ArtifactDescriptor(
                artifact_type=artifact_type,
                filename=filename,
                relative_path=(destination / filename)
                .relative_to(self.artifacts_root)
                .as_posix(),
                mime_type=mime_type,
                size_bytes=(destination / filename).stat().st_size,
                checksum=sha256_file(destination / filename),
                version=version,
                metadata_json={
                    "workflow_id": workflow_id,
                    "task_id": task_id,
                    "approved": True,
                    "approved_version": version,
                    "review": review.model_dump(mode="json"),
                },
            )
            for filename, artifact_type, mime_type in (
                ("manifest.json", "approved_manifest", "application/json"),
                ("product-package.zip", "approved_archive", "application/zip"),
            )
        ]


def evaluate_quality_gate(
    *,
    validation: ProductValidationReport,
    review: ProductQualityReview,
    expected_files: set[str],
    minimum_overall_score: float,
) -> QualityGateResult:
    if not validation.passed:
        return QualityGateResult(
            decision="reject",
            reasons=["Deterministic product validation failed"],
        )
    if review.decision == "reject":
        return QualityGateResult(
            decision="reject",
            reasons=["The independent reviewer rejected the product"],
        )
    reasons: list[str] = []
    if review.decision == "revise":
        reasons.append("The independent reviewer requested revisions")
    if review.overall_score < minimum_overall_score:
        reasons.append(
            f"Overall score {review.overall_score:g} is below "
            f"the required {minimum_overall_score:g}"
        )
    if any(issue.severity == "critical" for issue in review.issues):
        reasons.append("The review contains a critical issue")
    if set(review.approved_files) != expected_files or review.rejected_files:
        reasons.append("The reviewer did not approve every required product file")
    if reasons:
        return QualityGateResult(decision="revise", reasons=reasons)
    return QualityGateResult(decision="pass", reasons=[])


def _passed(name: str, details: str) -> ValidationCheck:
    return ValidationCheck(name=name, passed=True, details=details)


def _failed(name: str, details: str) -> ValidationCheck:
    return ValidationCheck(name=name, passed=False, details=details)


def _safe_component(value: str) -> bool:
    allowed = frozenset(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
    )
    return (
        bool(value)
        and value not in {".", ".."}
        and all(character in allowed for character in value)
    )


def _safe_filename(value: str) -> bool:
    return (
        bool(value)
        and value not in {".", ".."}
        and "/" not in value
        and "\\" not in value
        and Path(value).name == value
    )


def _safe_archive_name(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        _safe_filename(value)
        and not path.is_absolute()
        and ".." not in path.parts
        and len(path.parts) == 1
    )
