"""Shared payload loading and CLI commands for Advocu drafts and tags."""

import json
import sys
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Optional

import httpx
import typer
from rich.table import Table

from advocu import AdvocuAuthenticationError
from advocu import AdvocuError
from advocu import AdvocuHTTPError
from advocu import AdvocuNotFoundError
from advocu import AdvocuParseError
from advocu import AdvocuRateLimitError
from advocu import AdvocuValidationError
from advocu import find_possible_duplicates
from advocu.cli.output import FormatOption
from advocu.cli.output import console
from advocu.cli.output import emit
from advocu.cli.output import err_console
from advocu.cli.output import key_value_table
from advocu.cli.state import state
from advocu.client import duplicate_search_from_date
from advocu.models import WritableActivityType
from advocu.models import describe_enums
from advocu.models import describe_write_schema
from advocu.tags import search_tags

WRITABLE_TYPES_HELP = ", ".join(t.value for t in WritableActivityType)


def load_structured_input(json_text: str | None, from_file: str | None) -> dict[str, Any]:
    """Load a JSON/YAML object from ``--json`` and/or ``--from-file`` (or ``-`` for stdin)."""
    data: dict[str, Any] = {}
    if from_file is not None:
        raw = sys.stdin.read() if from_file == "-" else Path(from_file).read_text(encoding="utf-8")
        try:
            loaded = json.loads(raw)
        except ValueError:
            try:
                import yaml
            except ImportError as err:
                raise typer.BadParameter(
                    "Input file wasn't valid JSON and PyYAML isn't installed for YAML parsing."
                ) from err
            loaded = yaml.safe_load(raw)
        if not isinstance(loaded, dict):
            raise typer.BadParameter("Input file must contain a JSON/YAML object.")
        data.update(loaded)
    if json_text is not None:
        try:
            loaded = json.loads(json_text)
        except ValueError as err:
            raise typer.BadParameter(f"Invalid --json payload: {err}") from None
        if not isinstance(loaded, dict):
            raise typer.BadParameter("--json must be a JSON object.")
        data.update(loaded)
    return data


def merge_field_options(
    base: dict[str, Any],
    *,
    title: str | None = None,
    description: str | None = None,
    activity_date: str | None = None,
    activity_url: str | None = None,
    tags: list[str] | None = None,
    private: bool | None = None,
    additional_info: str | None = None,
    content_type: str | None = None,
    event_format: str | None = None,
    country: str | None = None,
    city: str | None = None,
    city_state: str | None = None,
    city_place_id: str | None = None,
    in_person_attendees: int | None = None,
    interaction_format: str | None = None,
    interaction_type: str | None = None,
    additional_links: str | None = None,
    product_description: str | None = None,
    why_is_significant: str | None = None,
    significance_type: str | None = None,
    readers: int | None = None,
    attendees: int | None = None,
    time_spent: int | None = None,
    impact: int | None = None,
) -> dict[str, Any]:
    """Merge explicit CLI field flags on top of a loaded dict."""
    payload = dict(base)
    simple = {
        "title": title,
        "description": description,
        "activityDate": activity_date,
        "activityUrl": activity_url,
        "additionalInfo": additional_info,
        "private": private,
        "contentType": content_type,
        "eventFormat": event_format,
        "country": country,
        "city": city,
        "cityState": city_state,
        "cityPlaceId": city_place_id,
        "inPersonAttendees": in_person_attendees,
        "format": interaction_format,
        "interactionType": interaction_type,
        "additionalLinks": additional_links,
        "productDescription": product_description,
        "whyIsSignificant": why_is_significant,
        "significanceType": significance_type,
    }
    for key, value in simple.items():
        if value is not None:
            payload[key] = value
    if tags:
        payload["tags"] = list(tags)

    metric_updates = {
        "readers": readers,
        "attendees": attendees,
        "timeSpent": time_spent,
        "impact": impact,
    }
    present_metrics = {k: v for k, v in metric_updates.items() if v is not None}
    if present_metrics:
        existing_metrics = payload.get("metrics")
        merged_metrics = dict(existing_metrics) if isinstance(existing_metrics, dict) else {}
        merged_metrics.update(present_metrics)
        payload["metrics"] = merged_metrics
    return payload


def create_draft(
    activity_type: Annotated[str, typer.Argument(help=f"Activity type: {WRITABLE_TYPES_HELP}.")],
    from_file: Annotated[
        Optional[str],
        typer.Option("--from-file", help="Load fields from a JSON or YAML file (use '-' for stdin)."),
    ] = None,
    json_payload: Annotated[
        Optional[str],
        typer.Option("--json", help="JSON object of fields to merge."),
    ] = None,
    title: Annotated[Optional[str], typer.Option("--title", help="Activity title (3-200 chars).")] = None,
    description: Annotated[Optional[str], typer.Option("--description", help="Description (max 2000 chars).")] = None,
    activity_date: Annotated[Optional[str], typer.Option("--date", help="Activity date (YYYY-MM-DD).")] = None,
    activity_url: Annotated[Optional[str], typer.Option("--url", help="Activity URL (http/https).")] = None,
    tag: Annotated[
        Optional[list[str]],
        typer.Option("--tag", help="Tag (repeatable; use `advocu tags list` to see valid draft tags)."),
    ] = None,
    private: Annotated[
        Optional[bool],
        typer.Option("--private/--public", help="Mark activity private or public."),
    ] = None,
    additional_info: Annotated[
        Optional[str],
        typer.Option("--additional-info", help="Additional info (max 2000 chars)."),
    ] = None,
    content_type: Annotated[
        Optional[str],
        typer.Option("--content-type", help="Content type (content-creation or product-feedback-given)."),
    ] = None,
    event_format: Annotated[
        Optional[str],
        typer.Option("--event-format", help="Event format: In-Person, Virtual, Hybrid."),
    ] = None,
    country: Annotated[Optional[str], typer.Option("--country", help="Event country (In-Person/Hybrid).")] = None,
    city: Annotated[Optional[str], typer.Option("--city", help="Event city (In-Person/Hybrid).")] = None,
    city_state: Annotated[Optional[str], typer.Option("--city-state", help="Event state/region.")] = None,
    city_place_id: Annotated[Optional[str], typer.Option("--city-place-id", help="Google Place ID for city.")] = None,
    in_person_attendees: Annotated[
        Optional[int],
        typer.Option("--in-person-attendees", help="In-person attendee count (Hybrid only)."),
    ] = None,
    interaction_format: Annotated[
        Optional[str],
        typer.Option("--interaction-format", help="Format (interaction-with-googlers)."),
    ] = None,
    interaction_type: Annotated[
        Optional[str],
        typer.Option("--interaction-type", help="Interaction type (interaction-with-googlers)."),
    ] = None,
    additional_links: Annotated[
        Optional[str],
        typer.Option("--additional-links", help="Additional links (interaction-with-googlers)."),
    ] = None,
    product_description: Annotated[
        Optional[str],
        typer.Option("--product-description", help="Product description (product-feedback-given, max 500)."),
    ] = None,
    why_is_significant: Annotated[
        Optional[str],
        typer.Option("--why-significant", help="Why the story is significant (stories)."),
    ] = None,
    significance_type: Annotated[
        Optional[str],
        typer.Option("--significance-type", help="Significance type (stories)."),
    ] = None,
    readers: Annotated[Optional[int], typer.Option("--readers", help="Readers count (content-creation).")] = None,
    attendees: Annotated[
        Optional[int],
        typer.Option("--attendees", help="Total attendees (mentoring, public-speaking, workshop)."),
    ] = None,
    time_spent: Annotated[
        Optional[int],
        typer.Option("--time-spent", help="Time spent in minutes (interaction-with-googlers, product-feedback-given)."),
    ] = None,
    impact: Annotated[Optional[int], typer.Option("--impact", help="Impact count (stories).")] = None,
    strict_tags: Annotated[
        bool,
        typer.Option("--strict-tags", help="Fail instead of warning if a tag isn't in TAGS_DRAFT."),
    ] = False,
    check_duplicates: Annotated[
        bool,
        typer.Option(
            "--check-duplicates",
            help="Check submitted activities for matching URL/title before creating (cannot see unsubmitted drafts).",
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Create the draft even if --check-duplicates finds possible matches."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and print the payload without sending it to Advocu."),
    ] = False,
    fmt: FormatOption = None,
) -> None:
    """Create an Advocu activity draft via POST /activity-drafts/{type}."""
    raw = load_structured_input(json_payload, from_file)
    merged = merge_field_options(
        raw,
        title=title,
        description=description,
        activity_date=activity_date,
        activity_url=activity_url,
        tags=tag,
        private=private,
        additional_info=additional_info,
        content_type=content_type,
        event_format=event_format,
        country=country,
        city=city,
        city_state=city_state,
        city_place_id=city_place_id,
        in_person_attendees=in_person_attendees,
        interaction_format=interaction_format,
        interaction_type=interaction_type,
        additional_links=additional_links,
        product_description=product_description,
        why_is_significant=why_is_significant,
        significance_type=significance_type,
        readers=readers,
        attendees=attendees,
        time_spent=time_spent,
        impact=impact,
    )

    with state.client() as client:
        try:
            prepared = client.prepare_draft(activity_type, merged, strict_tags=strict_tags)
        except ValueError as err:
            raise typer.BadParameter(str(err)) from None

        duplicates: list[dict[str, Any]] = []
        if check_duplicates:
            from_window = duplicate_search_from_date(prepared.payload.get("activityDate"))
            submitted = client.activities(from_date=from_window)
            duplicates = find_possible_duplicates(
                submitted,
                title=prepared.payload.get("title"),
                activity_url=prepared.payload.get("activityUrl"),
                activity_date=prepared.payload.get("activityDate"),
                activity_type=prepared.type_value,
            )

        if dry_run:
            result: dict[str, Any] = {
                "dry_run": True,
                "type": prepared.type_value,
                "payload": prepared.payload,
            }
            if prepared.warnings:
                result["warnings"] = prepared.warnings
            if check_duplicates:
                result["possible_duplicates"] = duplicates
            emit(result, fmt, lambda d: [key_value_table({"type": d["type"], "dry_run": True, **d["payload"]})])
            return

        if duplicates and not force:
            err_console.print(
                f"[yellow]Found {len(duplicates)} possible duplicate submitted activity(ies).[/yellow] "
                "Re-run with --force to create the draft anyway."
            )
            emit(duplicates, fmt)
            raise typer.Exit(1)

        try:
            created = client.create_draft(prepared)
        except (AdvocuError, httpx.RequestError) as err:
            if _is_ambiguous_draft_error(err):
                err_console.print(
                    "[yellow]Warning:[/yellow] The draft may have been created on Advocu's side; "
                    "check Advocu before retrying."
                )
            raise

    result = {"id": created.id, "type": prepared.type_value}
    if prepared.warnings:
        result["warnings"] = prepared.warnings
    emit(result, fmt, lambda d: [key_value_table(d, title="[green]Draft created[/green]")])


def _is_ambiguous_draft_error(err: Exception) -> bool:
    if isinstance(
        err,
        (AdvocuAuthenticationError, AdvocuRateLimitError, AdvocuNotFoundError, AdvocuValidationError),
    ):
        return False
    if isinstance(err, AdvocuHTTPError):
        return err.status_code is None or err.status_code == 408 or err.status_code >= 500
    return isinstance(err, (AdvocuParseError, httpx.RequestError, AdvocuError))


def draft_schema(
    activity_type: Annotated[str, typer.Argument(help=f"Activity type: {WRITABLE_TYPES_HELP}.")],
    fmt: FormatOption = None,
) -> None:
    """Show the fields, enums and constraints for a writable activity type."""
    try:
        info = describe_write_schema(activity_type)
    except ValueError as err:
        raise typer.BadParameter(str(err)) from None

    def table(data: dict[str, Any]):
        yield key_value_table(
            {
                "type": data["type"],
                "draft_endpoint": data["draft_endpoint"],
                "patch_endpoint": data["patch_endpoint"],
            },
            title=f"[bold]{data['type']}[/bold]",
        )
        schema = data["schema"]
        defs = schema.get("$defs", {})
        t = Table(header_style="bold", title="Fields")
        t.add_column("Field", style="cyan")
        t.add_column("Type / Values")
        for name, prop in schema.get("properties", {}).items():
            t.add_row(name, _describe_prop(prop, defs))
        yield t
        for note in data["notes"]:
            console.print(f"[dim]Note: {note}[/dim]")

    emit(info, fmt, table)


def _describe_prop(prop: dict[str, Any], defs: dict[str, Any]) -> str:
    """Format a JSON schema property into a concise readable string."""
    options = prop.get("anyOf", [prop])
    parts: list[str] = []
    for item in options:
        if item.get("type") == "null":
            continue
        if "$ref" in item:
            ref_name = item["$ref"].rsplit("/", 1)[-1]
            target = defs.get(ref_name, {})
            if "enum" in target:
                parts.append("enum: " + " | ".join(str(v) for v in target["enum"]))
            elif target.get("type") == "object":
                sub = ", ".join(target.get("properties", {}).keys())
                parts.append(f"object({sub})")
            else:
                parts.append(ref_name)
        elif item.get("type") == "array":
            parts.append("string[]")
        else:
            desc = str(item.get("type", "any"))
            limits = []
            if "minLength" in item:
                limits.append(f"min {item['minLength']}")
            if "maxLength" in item:
                limits.append(f"max {item['maxLength']}")
            if "minimum" in item:
                limits.append(f">= {item['minimum']}")
            if limits:
                desc += f" ({', '.join(limits)})"
            parts.append(desc)
    return ", ".join(parts) or "any"


def tags_list(
    scope: Annotated[
        str,
        typer.Option("--scope", "-s", help="Tag vocabulary: 'draft' (drafts) or 'all' (reading and updating)."),
    ] = "draft",
    search: Annotated[Optional[str], typer.Option("--search", "-q", help="Case-insensitive substring filter.")] = None,
    fmt: FormatOption = None,
) -> None:
    """List valid Advocu GDE tags."""
    try:
        matched = search_tags(search, scope=scope)
    except ValueError as err:
        raise typer.BadParameter(str(err)) from None

    rows = [{"tag": t, "trailing_space": t != t.rstrip()} for t in matched]

    def table(items: list[dict[str, Any]]):
        t = Table(header_style="bold", title=f"Advocu tags ({scope}, {len(items)})")
        t.add_column("Tag")
        t.add_column("Notes", style="dim")
        for item in items:
            note = "has trailing space in API" if item["trailing_space"] else ""
            t.add_row(repr(item["tag"]) if item["trailing_space"] else item["tag"], note)
        yield t

    emit(rows, fmt, table)


def enums_list(
    search: Annotated[
        Optional[str],
        typer.Option("--search", "-q", help="Case-insensitive filter across enum names, fields, and values."),
    ] = None,
    fmt: FormatOption = None,
) -> None:
    """List GDE activity types and field enumerations from the local models (no API calls)."""
    snapshot = describe_enums()
    if search:
        needle = search.strip().casefold()
        filtered_enums: dict[str, Any] = {}
        for name, info in snapshot["enums"].items():
            matched_values = [
                v
                for v in info["values"]
                if needle in v.casefold()
                or needle in name.casefold()
                or needle in info["field"].casefold()
                or any(needle in t.casefold() for t in info["activity_types"])
            ]
            if matched_values:
                filtered_enums[name] = {**info, "values": matched_values}
        snapshot = {
            **snapshot,
            "activity_types": {
                k: [v for v in vals if needle in v.casefold() or needle in k.casefold()]
                for k, vals in snapshot["activity_types"].items()
            },
            "enums": filtered_enums,
        }

    def table(data: dict[str, Any]):
        t = Table(header_style="bold", title="Advocu GDE Enumerations", caption=data["note"])
        t.add_column("Enum", style="cyan", no_wrap=True)
        t.add_column("Field", no_wrap=True)
        t.add_column("Activity Types")
        t.add_column("Values")
        for name, info in data["enums"].items():
            t.add_row(name, info["field"], ", ".join(info["activity_types"]), ", ".join(info["values"]))
        yield t

    emit(snapshot, fmt, table)


def build_drafts_app() -> typer.Typer:
    """Return a new ``drafts`` command group."""
    app = typer.Typer(help="Create activity drafts and inspect draft schemas.", no_args_is_help=True)
    app.command("create")(create_draft)
    app.command("schema")(draft_schema)
    return app


def build_tags_app() -> typer.Typer:
    """Return a new ``tags`` command group."""
    app = typer.Typer(help="List and search Advocu GDE activity tags.", no_args_is_help=True)
    app.command("list")(tags_list)
    return app


def build_enums_app() -> typer.Typer:
    """Return a new ``enums`` command group."""
    app = typer.Typer(help="List and search Advocu GDE activity types and field enumerations.", no_args_is_help=True)
    app.command("list")(enums_list)
    return app
