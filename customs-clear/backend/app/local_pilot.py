"""Local reference profile for pinned, previously prepared SQLite batches."""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Path as PathParam, Query

from .recovery_main import create_recovery_app


PINS = json.loads((Path(__file__).resolve().parents[1] / "data/local_pilot_pins.json").read_text())


def file_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def require_unchanged(path, identity):
    if file_identity(path) != identity or any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise OSError("Snapshot changed")


def verify(path, digest):
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError(f"Unexpected database sidecar for {path.name}")
    identity = file_identity(path)
    with path.open("rb") as stream:
        allowed = digest if isinstance(digest, list) else [digest]
        if hashlib.file_digest(stream, "sha256").hexdigest() not in allowed or identity != file_identity(path):
            raise ValueError(f"Snapshot mismatch for {path.name}")
    return identity


def verified_rate_parts(data):
    parts = {}
    for directory, chapters in (
        (data, PINS["chapters"]),
        (os.environ.get("TARIFF_PILOT_ADDITIONAL_RATES"), PINS["additional_chapters"]),
    ):
        if directory:
            root = Path(directory).resolve(strict=True)
            for chapter, entry in chapters.items():
                path = root / (chapter + ".sqlite")
                parts[chapter] = [(chapter + "00000000", chapter + "99999999", path, verify(path, entry["sha256"]))]

    directory = os.environ.get("TARIFF_PILOT_PARTITIONED_RATES")
    if directory:
        root = Path(directory).resolve(strict=True)
        # The original partitioned snapshot contains chapter 38 only.
        chapters = os.environ.get("TARIFF_PILOT_PARTITIONED_CHAPTERS", "38").split(",")
        for chapter in chapters:
            entry = PINS["partitioned_chapters"].get(chapter)
            if entry is None:
                raise ValueError("Unknown partitioned tariff chapter")
            if chapter in parts:
                raise ValueError("Duplicate tariff chapter")
            intervals = []
            for part in entry["parts"]:
                first, last = part["first"], part["last"]
                if (len(first) != 10 or len(last) != 10 or not first.isdigit() or not last.isdigit()
                        or not first.startswith(chapter) or not last.startswith(chapter)
                        or first > last or (intervals and first <= intervals[-1][1])):
                    raise ValueError("Invalid tariff partition bounds")
                path = root / part["file"]
                intervals.append((first, last, path, verify(path, part["sha256"])))
            if not intervals:
                raise ValueError("Missing tariff partitions")
            parts[chapter] = intervals
    return parts


def verify_reviewed_chapter(catalog, chapter, intervals, *, whole_chapter=False):
    """A complete reviewed chapter must have exactly the selectable codes of this catalog."""
    expected = {row[0] for row in catalog.execute(
        """SELECT n.code FROM recovery_navigation n
           WHERE n.chapter=? AND n.kind='coded' AND length(n.code)=10
             AND NOT EXISTS (SELECT 1 FROM recovery_navigation c WHERE c.parent_id=n.id)""",
        (chapter,),
    )}
    observed = set()
    for first, last, path, identity in intervals:
        require_unchanged(path, identity)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as part:
            codes = [row[0] for row in part.execute("SELECT hs_code FROM ett_normalization_results ORDER BY hs_code")]
        require_unchanged(path, identity)
        if (not codes or len(codes) != len(set(codes)) or observed.intersection(codes)
                or (not whole_chapter and (codes[0], codes[-1]) != (first, last))):
            raise ValueError(f"Несогласованные границы или повторы кодов ЕТТ в главе {chapter}")
        observed.update(codes)
    if observed != expected:
        raise ValueError(f"Коды ЕТТ главы {chapter} расходятся со справочником: "
                         f"вне справочника {len(observed - expected)}, без ставки {len(expected - observed)}")


def create_app():
    data = Path(os.environ["TARIFF_PILOT_DATA"]).resolve(strict=True)
    return _create_pinned_app(data, data / "catalog.sqlite", PINS["catalog"], verified_rate_parts(data))


def _create_pinned_app(data, catalog_path, catalog_sha256, rate_parts):
    """Assemble the local service from a selected, pinned structural snapshot and rate parts."""
    catalog_identity = file_identity(catalog_path)
    catalog = create_recovery_app(catalog_path, catalog_sha256, Path(os.environ["TNVED_RECOVERY_FRONTEND"]))
    require_unchanged(catalog_path, catalog_identity)
    whole_chapters = rate_parts.keys() & (PINS["chapters"].keys() | PINS["additional_chapters"].keys())
    displays = {}
    recipient_notes = {}
    if any(os.environ.get("TARIFF_PILOT_REVIEWED_" + key) for key in ("MANIFEST", "SHA256", "DIRECTORY")):
        from .services.local_ett_manifest import load_display_manifest, load_recipient_notes, load_reviewed_packages

        manifest = Path(os.environ["TARIFF_PILOT_REVIEWED_MANIFEST"])
        fingerprint = os.environ["TARIFF_PILOT_REVIEWED_SHA256"]
        directory = Path(os.environ["TARIFF_PILOT_REVIEWED_DIRECTORY"]).resolve(strict=True)
        chapters = load_reviewed_packages(manifest, fingerprint, directory)
        displays = load_display_manifest(manifest, fingerprint)
        recipient_notes = load_recipient_notes(manifest, fingerprint)
        for chapter, item in chapters.items():
            if chapter in rate_parts:
                raise ValueError("duplicate chapter in reviewed manifest")
            intervals = [
                (part["first"], part["last"], directory / part["file"], verify(directory / part["file"], part["sha256"]))
                for part in item["parts"]
            ]
            rate_parts[chapter] = intervals
    with closing(sqlite3.connect(catalog_path.as_uri() + "?mode=ro&immutable=1", uri=True)) as catalog_db:
        for chapter, intervals in rate_parts.items():
            # The original single-file chapter reader uses the complete chapter's routing range.
            verify_reviewed_chapter(catalog_db, chapter, intervals, whole_chapter=chapter in whole_chapters)
    require_unchanged(catalog_path, catalog_identity)
    # The production reader sets SQLite WAL pragmas. Give it its own disposable
    # copy of the public registry table, without job tables, users or client data.
    registry = data / "public-acts.sqlite"
    scratch = tempfile.TemporaryDirectory(prefix="tariff-public-acts-")
    local_registry = Path(scratch.name) / registry.name
    shutil.copyfile(registry, local_registry)
    verify(local_registry, PINS["public_acts"])
    os.environ["DATABASE_URL"] = "sqlite:///" + str(local_registry)
    from .db import engine
    if engine.url.database != str(local_registry) or engine.url.drivername != "sqlite":
        raise RuntimeError("Start the pilot in a dedicated process")
    from .local_pilot_payments import catalog_code_issue, pilot_catalog_reader, pilot_payment_router
    from .services.normative_store import list_tr_ts_acts

    app = FastAPI(title="Tariff — локальная справочная карточка")
    app.state.registry_tempdir = scratch

    def check_catalog_snapshot():
        require_unchanged(catalog_path, catalog_identity)

    @app.middleware("http")
    async def local_resources_only(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
            "object-src 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/api/local-ett/{code}")
    def saved_rate(code: Annotated[str, PathParam(pattern=r"^[0-9]{10}$")]):
        batch = next(((path, identity) for first, last, path, identity in rate_parts.get(code[:2], ())
                      if first <= code <= last), None)
        if batch is None:
            return {"rate": None}
        path, identity = batch
        try:
            require_unchanged(path, identity)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute(
                    """SELECT n.hs_code, n.original_duty_text, n.original_supplementary_unit,
                              n.syntax_status, n.ambiguity_reason, n.legal_status, n.source_revision,
                              n.page_number, n.line_number, s.source_url, s.sha256 AS pdf_sha256
                       FROM ett_normalization_results n
                       JOIN source_objects s ON s.source_id = n.source_id
                       JOIN ett_collected_rows r ON r.source_id=n.source_id AND r.row_sha256=n.raw_row_sha256
                       WHERE n.hs_code=? AND n.verified=0 AND n.admitted=0 AND n.legal_status='UNVERIFIED'""",
                    (code,),
                ).fetchall()
                if len(rows) > 1:
                    raise ValueError("Multiple candidates")
                if not rows:
                    return {"rate": None}
                row = dict(rows[0])
                doc = displays.get(row["pdf_sha256"])
                if doc is not None:
                    style = doc["rates"].get(code)
                    if not style or (style["raw"], style["unit"], style["page"]) != (
                        row["original_duty_text"], row["original_supplementary_unit"], row["page_number"]
                    ):
                        raise ValueError("Display entry differs from the source row")
                    row["display"] = {"text": style["display"], "note": style["marker"] or "",
                                      "limitation": style["limitation"], "unit": style.get("display_unit", style["unit"])}
                notes = (doc["notes"] if doc is not None else []) + recipient_notes.get(row["pdf_sha256"], [])
                if notes or doc is not None:
                    row["source_notes"] = [
                        {key: note[key] for key in ("label", "page", "scope", "limitation", "source_url", "source_pdf_sha256") if key in note}
                        for note in notes if note["scope"] != "code_prefixes"
                        or any(code.startswith(prefix) for prefix in note["prefixes"])
                    ]
                return {"rate": row}
        except (OSError, sqlite3.Error, ValueError) as error:
            raise HTTPException(503, "Требуется проверить локальную копию партии ЕТТ") from error

    app.include_router(pilot_payment_router(catalog_path, check_catalog_snapshot, local_registry, saved_rate))

    @app.get("/api/non_tariff/tr-ts-registry")
    def registry_lookup(q: str = Query(default="", max_length=160), limit: int = Query(200, ge=1, le=500)):
        # The pinned public snapshot contains nine acts. Filter the same rows
        # returned to the card, including the subject in the full title.
        needle = q.strip().casefold()
        items = [
            act for act in list_tr_ts_acts(limit=500)
            if any(needle in act[field].casefold() for field in ("act_code", "short_name", "full_title"))
        ]
        return {"status": "OK", "items": items[:limit]}

    login_enabled = os.environ.get("TARIFF_PILOT_LOGIN") == "1"

    backup_directory = os.environ.get("TARIFF_PILOT_DRAFT_BACKUP_DIRECTORY")
    if (bool(backup_directory) != bool(os.environ.get("TARIFF_PILOT_DRAFT_BACKUP_MODE"))
            or (backup_directory and not login_enabled)):
        raise ValueError("Local invoice recovery requires an authenticated backup configuration")

    @app.get("/api/local-invoice/profile")
    def invoice_profile():
        return {"enabled": login_enabled, "draft_backup": bool(backup_directory)}

    if login_enabled:
        from .api.local_pilot_invoice import InvoiceSelection, pilot_invoice_router
        from .api.auth import router as auth_router
        from .api.non_tariff import NormativeBlockItemIn, NormativeBlockRequest, normative_response
        from .security import require_authenticated_user
        from .services.local_pilot_ntm import archive_normative_block

        from pydantic import Field, field_validator

        class LocalNormativeItem(NormativeBlockItemIn):
            invoice_selection: InvoiceSelection | None = None
            publication_kind: Literal[
                "unknown", "child_printed_book", "child_picture_book", "child_coloring_book", "textbook", "toy_book",
                "school_exercise_book", "office_notepad", "printed_workbook",
            ] = "unknown"
            reader_age_years: Annotated[int, Field(strict=True, ge=0, le=18)] | None = None
            textile_use: Literal["unknown", "adult_clothing", "child_clothing", "technical", "adult_home_furnishing", "child"] = "unknown"
            textile_stage: Literal["unknown", "finished_fabric_roll", "greige_for_finishing", "raw_fibre", "finished_article", "finished_curtain", "raw_for_finishing"] = "unknown"
            apparel_audience: Literal["unknown", "adult", "child"] = "unknown"
            apparel_kind: Literal["unknown", "clothing", "underwear", "hosiery", "outerwear", "footwear",
                                  "coarse_felt_footwear", "bed_linen", "special", "other"] = "unknown"
            apparel_layer: Literal["unknown", "first", "second", "third"] = "unknown"
            apparel_age_months: Annotated[int, Field(strict=True, ge=0, le=215)] | None = None
            care_use: Literal["unknown", "feeding_teat", "soother", "child_bath", "child_potty", "household_basin", "adult", "medical", "used", "custom", "other"] = "unknown"
            care_material: Literal["unknown", "vulcanized_rubber", "rubber_latex", "silicone", "polypropylene", "metal", "pressed_steel", "other"] = "unknown"
            care_supply: Literal["unknown", "series", "batch"] = "unknown"
            child_care_age_months: Annotated[int, Field(strict=True, ge=0, le=216)] | None = None
            toothbrush_use: Literal["unknown", "child_manual", "adult", "denture", "medical", "used", "custom", "electric"] = "unknown"
            toothbrush_supply: Literal["unknown", "series", "batch"] = "unknown"
            toothbrush_age_years: Annotated[int, Field(strict=True, ge=0, le=18)] | None = None
            beverage_form: Literal["unknown", "ordinary_grape_juice", "still_grape_wine", "specialized_juice"] = "unknown"
            beverage_route: Literal["unknown", "commercial_chile_to_ru", "personal", "other"] = "unknown"
            dairy_form: Literal["unknown", "pasteurized_milk", "milk_powder", "dairy_ice_cream", "fruit_ice", "other"] = "unknown"
            dairy_consignment: Literal["unknown", "commercial_food", "personal_luggage", "other"] = "unknown"
            dairy_route: Literal["unknown", "third_country_to_ru", "eaeu", "other"] = "unknown"
            dairy_animal_share: Literal["unknown", "lt50", "ge50"] = "unknown"
            fruit_form: Literal["unknown", "fresh_whole", "cooked_jam", "preserved_citrus", "dried", "other"] = "unknown"
            fruit_consignment: Literal["unknown", "commercial_food", "passenger_baggage", "postal", "other"] = "unknown"
            fruit_origin: Literal["unknown", "EG", "other_third_country", "eaeu"] = "unknown"
            vehicle_kind: Literal["unknown", "m1_passenger", "replacement_wheel", "vehicle_seat", "vehicle_headrest", "other"] = "unknown"
            headrest_category: Literal["unknown", "m1", "other"] = "unknown"
            seat_configuration: Literal["unknown", "complete", "integrated", "separate"] = "unknown"
            vehicle_context: Literal["unknown", "series", "single", "replacement", "assembly", "used_component",
                                     "temporary", "special", "other"] = "unknown"
            furniture_use: Literal["unknown", "household_wardrobe", "child_wardrobe", "preschool_wardrobe",
                                   "school_wardrobe", "other"] = "unknown"
            furniture_state: Literal["unknown", "new_complete", "new_disassembled", "part", "used",
                                     "exhibition", "individual_order", "other"] = "unknown"
            electrical_kind: Literal["unknown", "personal_computer", "household_vacuum", "network_router", "other"] = "unknown"
            electrical_supply: Literal["unknown", "ac_in_range", "dc_in_range", "outside_range"] = "unknown"
            electrical_radio: Literal["unknown", "present", "absent"] = "unknown"
            electrical_crypto: Literal["unknown", "present", "absent"] = "unknown"
            electrical_scope: Literal["unknown", "new_finished", "used", "component", "special"] = "unknown"
            operation_direction: Literal["unknown", "import", "export"] = "unknown"
            operation_date: date | None = None
            textile_release_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = None
            tableware_use: Literal[
                "unknown", "child_food_glass", "child_drinking_cup",
                "enameled_steel_household", "enameled_cast_iron_household", "other_household_item",
                "stainless_tableware", "stainless_cutlery", "stainless_mixed_plated_set",
                "adult_ceramic_food", "food_decorative_ceramic", "adult_artistic_ceramic",
                "heat_resistant_colorless_glass", "glass_ceramic_cookware", "child_food_ceramic", "non_food",
            ] = "unknown"
            tableware_age: Literal["unknown", "under_3", "over_3", "exactly_3", "adult"] = "unknown"

            @field_validator("textile_release_date")
            @classmethod
            def check_calendar_date(cls, value: str | None) -> str | None:
                if value is not None:
                    date.fromisoformat(value)
                return value

        class LocalNormativeRequest(NormativeBlockRequest):
            items: list[LocalNormativeItem]

        async def check_local_position(item: LocalNormativeItem, user: dict):
            code = item.hs_code.strip().replace(" ", "")
            clarification = None
            if item.invoice_selection is not None:
                if code not in {"9401200009", "9401990009"}:
                    raise HTTPException(422, "Проверка по строке инвойса для этого кода пока недоступна.")
                line = invoices.requirements_line(user, item.invoice_selection, code, item.description)
                clarification = line["clarification"]
            with pilot_catalog_reader(catalog_path, check_catalog_snapshot) as store:
                issue = catalog_code_issue(store, code)
                if issue:
                    raise HTTPException(422, issue["message"])
                return archive_normative_block(
                    code, item.description, country=item.country, invoice_clarification=clarification,
                    operation_direction=item.operation_direction, operation_date=item.operation_date,
                    permits=[permit.model_dump() for permit in item.permits],
                    tableware_use=item.tableware_use, tableware_age=item.tableware_age,
                    publication_kind=item.publication_kind, reader_age_years=item.reader_age_years,
                    textile_use=item.textile_use, textile_stage=item.textile_stage,
                    textile_release_date=item.textile_release_date,
                    care_use=item.care_use, care_material=item.care_material, care_supply=item.care_supply,
                    child_care_age_months=item.child_care_age_months,
                    toothbrush_use=item.toothbrush_use, toothbrush_supply=item.toothbrush_supply,
                    toothbrush_age_years=item.toothbrush_age_years,
                    beverage_form=item.beverage_form, beverage_route=item.beverage_route,
                    dairy_form=item.dairy_form, dairy_consignment=item.dairy_consignment,
                    dairy_route=item.dairy_route, dairy_animal_share=item.dairy_animal_share,
                    fruit_form=item.fruit_form, fruit_consignment=item.fruit_consignment, fruit_origin=item.fruit_origin,
                    vehicle_kind=item.vehicle_kind, vehicle_context=item.vehicle_context,
                    seat_configuration=item.seat_configuration, headrest_category=item.headrest_category,
                    furniture_use=item.furniture_use, furniture_state=item.furniture_state,
                    electrical_kind=item.electrical_kind, electrical_supply=item.electrical_supply,
                    electrical_radio=item.electrical_radio, electrical_crypto=item.electrical_crypto,
                    electrical_scope=item.electrical_scope,
                    apparel_audience=item.apparel_audience, apparel_kind=item.apparel_kind,
                    apparel_layer=item.apparel_layer, apparel_age_months=item.apparel_age_months,
                )

        app.include_router(auth_router, prefix="/api/auth")
        from .services.local_pilot_invoice import PilotDrafts

        drafts = PilotDrafts(Path(scratch.name))
        if backup_directory:
            from .local_pilot_profile import LocalDraftBackup

            mode = os.environ.get("TARIFF_PILOT_DRAFT_BACKUP_MODE")
            if mode not in ("create", "open") or os.environ.get("TARIFF_PILOT_RESUME_DRAFTS"):
                raise ValueError("Select exactly one local invoice recovery operation")
            drafts.backup = LocalDraftBackup(Path(backup_directory), os.environ["SECRET_KEY"], drafts.path, create=mode == "create")
            app.router.add_event_handler("shutdown", drafts.backup.close)
        invoices = pilot_invoice_router(catalog_path, check_catalog_snapshot, Path(scratch.name), drafts=drafts)
        app.include_router(invoices)
        if prior_drafts := os.environ.pop("TARIFF_PILOT_RESUME_DRAFTS", None):
            from .local_pilot_profile import restore_local_drafts

            restore_local_drafts(Path(prior_drafts), Path(scratch.name) / "invoice-drafts.sqlite")

        @app.post("/api/non_tariff/normative-block")
        async def local_normative_block(req: LocalNormativeRequest, user: dict = Depends(require_authenticated_user)):
            response = await normative_response(req.items, lambda item: check_local_position(item, user))
            response.headers["Cache-Control"] = "private, no-store"
            return response
    else:
        @app.post("/api/non_tariff/normative-block")
        def protected_service_unavailable():
            raise HTTPException(503, "Защищённый нормативный сервис не подключён к локальному профилю")

    # Mount after the additional endpoints so the existing SPA keeps its routes.
    app.mount("/", catalog)
    return app
