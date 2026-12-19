"""CLI commands for listing, inspecting, updating and summarizing Advocu activities."""

from typing import Annotated
from typing import Any
from typing import Optional

import typer
from rich.table import Table

from advocu import filter_activities
from advocu import views
from advocu.cli.drafts import WRITABLE_TYPES_HELP
from advocu.cli.drafts import load_structured_input
from advocu.cli.drafts import merge_field_options
from advocu.cli.output import FormatOption
from advocu.cli.output import emit
from advocu.cli.output import key_value_table
from advocu.cli.state import state
from advocu.models import WRITE_MODELS
from advocu.models import resolve_writable_type
from advocu.stats import summarize_activities
from advocu.views import RICH_TEXT_FIELDS
from advocu.views import find_html_downgrades


def activities_list(
    from_date: Annotated[
        Optional[str],
        typer.Option("--from", help="Submission date from (inclusive, YYYY-MM-DD or ISO-8601)."),
    ] = None,
    to_date: Annotated[
        Optional[str],
        typer.Option("--to", help="Submission date to (exclusive, YYYY-MM-DD or ISO-8601)."),
    ] = None,
    updated_after: Annotated[
        Optional[str],
        typer.Option("--updated-after", help="Only activities updated after this timestamp."),
    ] = None,
    activity_type: Annotated[
        Optional[str],
        typer.Option("--type", "-t", help="Filter by activity type (client-side)."),
    ] = None,
    tag: Annotated[
        Optional[str],
        typer.Option("--tag", help="Filter by tag (case-insensitive, client-side)."),
    ] = None,
    page: Annotated[int, typer.Option("--page", help="Page number (0-indexed) when using --no-all.")] = 0,
    size: Annotated[int, typer.Option("--size", help="Page size (1-100).")] = 100,
    fetch_all: Annotated[
        bool,
        typer.Option("--all/--no-all", help="Fetch all pages automatically (default) or only --page."),
    ] = True,
    max_pages: Annotated[
        Optional[int],
        typer.Option("--max-pages", help="Maximum pages to fetch when --all is enabled."),
    ] = None,
    include_archived: Annotated[
        bool,
        typer.Option("--include-archived/--exclude-archived", help="Include archived activities."),
    ] = True,
    details: Annotated[
        bool,
        typer.Option("--details", help="Output full activity detail objects instead of summary rows."),
    ] = False,
    fmt: FormatOption = None,
) -> None:
    """List your Advocu activities."""
    with state.client() as client:
        if fetch_all:
            items = client.activities(
                from_date=from_date,
                to_date=to_date,
                updated_after=updated_after,
                page_size=size,
                max_pages=max_pages,
                activity_type=activity_type,
                tag=tag,
                include_archived=include_archived,
            )
        else:
            batch = client.activities_page(
                from_date=from_date,
                to_date=to_date,
                updated_after=updated_after,
                page=page,
                size=size,
            )
            items = filter_activities(
                batch.content,
                activity_type=activity_type,
                tag=tag,
                include_archived=include_archived,
            )

    data = [views.activity_detail(a) if details else views.activity_summary(a) for a in items]

    def table(rows: list[dict[str, Any]]):
        t = Table(header_style="bold", title=f"Activities ({len(rows)})")
        t.add_column("Date", no_wrap=True)
        t.add_column("Type", style="cyan", no_wrap=True)
        t.add_column("Title")
        t.add_column("Metric", justify="right", no_wrap=True)
        t.add_column("ID", style="dim", no_wrap=True)
        for row in rows:
            if details:
                d = row.get("data", {})
                date_str = str(d.get("activityDate") or str(row.get("submissionDate", ""))[:10])
                title_str = str(d.get("title") or "")
                metric_str = ""
            else:
                date_str = str(row.get("date") or "")
                title_str = str(row.get("title") or "")
                metric_str = str(row.get("metric") or "")
            t.add_row(date_str, str(row.get("type") or ""), title_str, metric_str, str(row.get("id") or ""))
        yield t

    emit(data, fmt, table)


def activities_get(
    activity_id: Annotated[str, typer.Argument(help="Activity ID to inspect.")],
    from_date: Annotated[
        Optional[str],
        typer.Option("--from", help="Narrow search by submission date from (inclusive)."),
    ] = None,
    to_date: Annotated[
        Optional[str],
        typer.Option("--to", help="Narrow search by submission date to (exclusive)."),
    ] = None,
    raw_rich_text: Annotated[
        bool,
        typer.Option(
            "--raw-rich-text/--plain-text",
            help="Keep raw HTML rich-text fields alongside *_plain_text (default) or collapse to plain text.",
        ),
    ] = True,
    fmt: FormatOption = None,
) -> None:
    """Get full details for one activity by ID."""
    with state.client() as client:
        item = client.activity(activity_id, from_date=from_date, to_date=to_date)
    data = views.activity_detail(item, include_raw_rich_text=raw_rich_text)

    def table(d: dict[str, Any]):
        top = {k: v for k, v in d.items() if k != "data"}
        yield key_value_table(top, title=f"[bold]{d['type']}[/bold] ({d['id']})")
        yield key_value_table(d["data"], title="Data")

    emit(data, fmt, table)


def activities_update(
    activity_id: Annotated[str, typer.Argument(help="Activity ID to update.")],
    activity_type: Annotated[
        Optional[str],
        typer.Option("--type", "-t", help=f"Activity type for local validation: {WRITABLE_TYPES_HELP}."),
    ] = None,
    from_file: Annotated[
        Optional[str],
        typer.Option("--from-file", help="Load fields from a JSON or YAML file (use '-' for stdin)."),
    ] = None,
    json_payload: Annotated[
        Optional[str],
        typer.Option("--json", help="JSON object of fields to update."),
    ] = None,
    title: Annotated[Optional[str], typer.Option("--title", help="Activity title (3-200 chars).")] = None,
    description: Annotated[Optional[str], typer.Option("--description", help="Description (max 2000 chars).")] = None,
    activity_date: Annotated[Optional[str], typer.Option("--date", help="Activity date (YYYY-MM-DD).")] = None,
    activity_url: Annotated[Optional[str], typer.Option("--url", help="Activity URL (http/https).")] = None,
    tag: Annotated[Optional[list[str]], typer.Option("--tag", help="Tag (repeatable; replaces tags list).")] = None,
    private: Annotated[
        Optional[bool],
        typer.Option("--private/--public", help="Mark activity private or public."),
    ] = None,
    additional_info: Annotated[Optional[str], typer.Option("--additional-info", help="Additional info.")] = None,
    content_type: Annotated[Optional[str], typer.Option("--content-type", help="Content type.")] = None,
    event_format: Annotated[Optional[str], typer.Option("--event-format", help="Event format.")] = None,
    country: Annotated[Optional[str], typer.Option("--country", help="Event country.")] = None,
    city: Annotated[Optional[str], typer.Option("--city", help="Event city.")] = None,
    city_state: Annotated[Optional[str], typer.Option("--city-state", help="Event state/region.")] = None,
    city_place_id: Annotated[Optional[str], typer.Option("--city-place-id", help="Google Place ID.")] = None,
    in_person_attendees: Annotated[
        Optional[int], typer.Option("--in-person-attendees", help="In-person attendees.")
    ] = None,
    interaction_format: Annotated[
        Optional[str], typer.Option("--interaction-format", help="Interaction format.")
    ] = None,
    interaction_type: Annotated[Optional[str], typer.Option("--interaction-type", help="Interaction type.")] = None,
    additional_links: Annotated[Optional[str], typer.Option("--additional-links", help="Additional links.")] = None,
    product_description: Annotated[
        Optional[str], typer.Option("--product-description", help="Product description.")
    ] = None,
    why_is_significant: Annotated[Optional[str], typer.Option("--why-significant", help="Why significant.")] = None,
    significance_type: Annotated[Optional[str], typer.Option("--significance-type", help="Significance type.")] = None,
    readers: Annotated[Optional[int], typer.Option("--readers", help="Readers count.")] = None,
    attendees: Annotated[Optional[int], typer.Option("--attendees", help="Total attendees.")] = None,
    time_spent: Annotated[Optional[int], typer.Option("--time-spent", help="Time spent in minutes.")] = None,
    impact: Annotated[Optional[int], typer.Option("--impact", help="Impact count.")] = None,
    strict_tags: Annotated[
        bool,
        typer.Option("--strict-tags", help="Fail instead of warning if a tag isn't in TAGS_ALL."),
    ] = False,
    allow_html_downgrade: Annotated[
        bool,
        typer.Option(
            "--allow-html-downgrade",
            help="Allow replacing stored HTML rich-text fields with plain text.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and print the PATCH body without sending it."),
    ] = False,
    fmt: FormatOption = None,
) -> None:
    """Partially update an existing activity via PATCH /activities/{activityId}.

    Note: tags and metrics replace existing values (send the full tag list to add
    a tag), and rich-text fields replace stored HTML.
    """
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
    if not merged:
        raise typer.BadParameter("Provide at least one field to update via options, --json or --from-file.")

    touches_rich_text = any(k in merged for k in RICH_TEXT_FIELDS)
    needs_lookup = activity_type is None or (touches_rich_text and not allow_html_downgrade)

    with state.client() as client:
        existing = client.activity(activity_id) if needs_lookup else None
        if existing is not None:
            if not existing.is_writable:
                raise typer.BadParameter(
                    f"Activity {activity_id!r} has type {existing.type_value!r}, "
                    "which is read-only and cannot be updated."
                )
            resolved = resolve_writable_type(activity_type or existing.type_value)
        else:
            assert activity_type is not None
            try:
                resolved = resolve_writable_type(activity_type)
            except ValueError as err:
                raise typer.BadParameter(str(err)) from None

        model = WRITE_MODELS[resolved].model_validate(merged)
        validated_payload = model.to_payload(for_draft=False, strict_tags=strict_tags)

        if existing is not None and not allow_html_downgrade:
            downgraded = find_html_downgrades(existing, validated_payload)
            if downgraded:
                fields_text = ", ".join(downgraded)
                raise typer.BadParameter(
                    f"Refusing to overwrite HTML markup in {fields_text} with plain text. "
                    "Send HTML markup or pass --allow-html-downgrade."
                )

        if dry_run:
            result = {"dry_run": True, "id": activity_id, "type": resolved.value, "body": {"data": validated_payload}}
            emit(result, fmt, lambda d: [key_value_table({"id": d["id"], "dry_run": True, **d["body"]["data"]})])
            return

        updated = client.update_activity(
            activity_id,
            model,
            activity_type=resolved,
            strict_tags=strict_tags,
            allow_html_downgrade=allow_html_downgrade,
        )
    data = views.activity_detail(updated)
    emit(data, fmt, lambda d: [key_value_table(d["data"], title=f"[green]Updated {d['id']}[/green]")])


def activities_stats(
    from_date: Annotated[
        Optional[str],
        typer.Option("--from", help="Submission date from (inclusive, YYYY-MM-DD or ISO-8601)."),
    ] = None,
    to_date: Annotated[
        Optional[str],
        typer.Option("--to", help="Submission date to (exclusive, YYYY-MM-DD or ISO-8601)."),
    ] = None,
    updated_after: Annotated[
        Optional[str],
        typer.Option("--updated-after", help="Only activities updated after this timestamp."),
    ] = None,
    activity_type: Annotated[
        Optional[str],
        typer.Option("--type", "-t", help="Filter by activity type."),
    ] = None,
    tag: Annotated[Optional[str], typer.Option("--tag", help="Filter by tag.")] = None,
    include_archived: Annotated[
        bool,
        typer.Option("--include-archived/--exclude-archived", help="Include archived activities."),
    ] = True,
    fmt: FormatOption = None,
) -> None:
    """Summarize your Advocu activities by type, year, tag and metrics."""
    with state.client() as client:
        items = client.activities(
            from_date=from_date,
            to_date=to_date,
            updated_after=updated_after,
            activity_type=activity_type,
            tag=tag,
            include_archived=include_archived,
        )
    data = views.stats_view(summarize_activities(items))

    def table(d: dict[str, Any]):
        overview = {
            "total": d["total"],
            "active": d["active"],
            "archived": d["archived"],
            "public": d["public"],
            "private": d["private"],
            "date_range": (
                f"{d['earliest_activity_date']} .. {d['latest_activity_date']}" if d["earliest_activity_date"] else ""
            ),
        }
        yield key_value_table(overview, title="[bold]Summary[/bold]")
        if d["by_type"]:
            yield key_value_table(d["by_type"], title="By Type")
        if d["metrics"]:
            yield key_value_table(d["metrics"], title="Metrics")
        if d["by_year"]:
            yield key_value_table(d["by_year"], title="By Year")
        if d["by_tag"]:
            top_tags = dict(list(d["by_tag"].items())[:15])
            yield key_value_table(top_tags, title="Top Tags")

    emit(data, fmt, table)


def build_activities_app() -> typer.Typer:
    """Return a new ``activities`` command group."""
    app = typer.Typer(help="List, inspect, update and summarize Advocu activities.", no_args_is_help=True)
    app.command("list")(activities_list)
    app.command("get")(activities_get)
    app.command("update")(activities_update)
    app.command("stats")(activities_stats)
    return app
