"""Nothing reached over MCP may print, queue, control a printer or delete.

``GUARDED`` is every service that starts with ``deny_over_mcp()``. A new
function that looks like one of those must be added to it, or to ``EXEMPT``
with the reason it is safe.
"""

from __future__ import annotations

import ast
import inspect
import re
from importlib import import_module
from pathlib import Path

import anyio
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import mcp_guard

APP = Path(__file__).parents[1] / "app"
SCANNED = ("api", "services")

GUARDED = set(
    [
        "api.archives_extras:delete_photo",
        "api.drying:cancel_schedule",
        "api.drying:create_schedule",
        "api.models:bulk_delete_models",
        "api.models:delete_model",
        "api.models:redownload_model",
        "api.plate_check:delete_reference",
        "api.printer_control:run_command",
        "api.printer_ops:delete_sd",
        "api.printer_ops:post_ams_restore",
        "api.printer_ops:print_sd",
        "api.printers:_publish_command",
        "api.printers:delete_printer",
        "api.printers:firmware_upload",
        "api.profiles:delete_profile",
        "api.profiles:delete_recipe",
        "api.schedules:run_job_now",
        "services.archive_blobs:delete_archives",
        "services.archive_purge:run_purge",
        "services.batches:create_batch",
        "services.batches:delete_batch",
        "services.batches:dispatch_batch",
        "services.batches:enqueue_plates",
        "services.batches:patch_batch",
        "services.batches:ungroup_batch",
        "services.billing:retry_over_budget",
        "services.blob_sweep:run_locked",
        "services.library:_hard_delete_file_row",
        "services.library:bulk_hard_delete_models",
        "services.library:delete_file",
        "services.library:hard_delete_model",
        "services.library:try_delete_duplicate_copy",
        "services.pipelines:run_pipeline",
        "services.plate_guard:acknowledge_plate",
        "services.plate_guard:fire_cleared",
        "services.print_plan:create_job",
        "services.print_plan:create_job_sync",
        "services.prints:delete_archive_full",
        "services.prints:delete_print",
        "services.projects:delete_attachment",
        "services.projects:delete_project",
        "services.projects:queue_remaining",
        "services.queue:cancel_schedule",
        "services.queue:cancel_slicing",
        "services.queue:enqueue_file",
        "services.queue:enqueue_model",
        "services.queue:move_entry",
        "services.queue:remove_entry",
        "services.queue:resume_printer_queue",
        "services.queue:retry_entry",
        "services.queue:review_entry",
        "services.queue:start_entry",
        "services.queue:update_entry",
        "services.queue_schedule:send_command",
        "services.smart_plugs.manager:command",
        "services.trash:auto_purge_sync",
        "services.trash:move_to_trash",
        "services.trash:purge",
        "services.trash:purge_all",
        "services.trash:purge_model_sync",
        "services.trash:restore",
    ]
)

_EXEMPT: dict[str, str] = {
    "only reads or computes": """
        services.review:review_printers
        api.archives:require_print_access
        api.archives:reprint_archive
        api.archives_extras:get_purge_settings
        api.archives_extras:_purge_cfg
        api.archives_extras:purge_preview
        api.archives_extras:_purge_next_run
        api.archives_extras:purge_stats
        api.ext_v2:list_print_jobs
        api.obico:_run_checks
        api.obico:_can_print
        api.print_flow:plan_print
        api.print_jobs:list_print_jobs
        api.print_jobs:get_print_job
        api.prints:list_prints
        api.queue:review_inbox
        api.queue:review_inbox_count
        api.trash:list_trash
        services.archive:_find_same_print
        services.hms:decode_print_error
        services.library:move_target_clash
        services.permissions:can_print_async
        services.permissions:can_print_sync
        services.print_plan:_can_print
        services.printer_overview:total_print_hours
        services.printer_state:dispatch_idle
        services.printer_stream:fingerprint
        services.prints:visible_prints
        services.prints:list_prints
        services.prints:_get_print_or_404
        services.queue:review_inbox
        services.queue:review_inbox_count
        services.smart_plugs.manager:_queue_targets
        services.smart_plugs.manager:_queue_wanted
        services.smart_plugs.manager:_print_ended_since_on
        services.stats:_recent_prints
        services.trash:list_trash
    """,
    "only calls a guarded service": """
        api.archives:delete_archive
        api.archives_extras:_run
        api.archives_extras:purge_run
        api.batches:delete_batch
        api.batches:dispatch_batch
        api.ext_v2:start_print
        api.ext_v2:_command
        api.ext_v2:enqueue
        api.ext_v2:start_slice
        api.files:delete_file
        api.kprofiles:delete_kprofile
        api.pipelines:run_pipeline
        api.print_flow:send_print
        api.printers:start_print
        api.printers:pause_printer
        api.printers:resume_printer
        api.printers:stop_printer
        api.prints:delete_print
        api.projects:delete_project
        api.projects:delete_attachment
        api.projects:queue_remaining
        api.queue:enqueue
        api.queue:enqueue_plates
        api.queue:retry_entry
        api.queue:review_entry
        api.queue:move_entry
        api.queue:start_entry
        api.queue:resume_printer_queue
        api.slice_jobs:start_slice
        api.smart_plugs:_command
        api.trash:restore
        api.trash:purge
        api.trash:purge_all
    """,
    "helper of a guarded or allowed service": """
        services.batches:_enqueue_plates_into
        services.library:_forget_pending_deletes
        services.pending_deletes:queue_sync
        services.pending_deletes:queue_async
        services.pending_deletes:delete_collecting
        services.pending_deletes:delete_temp
        services.pending_deletes:_purge_one
        services.pending_deletes:purge
        services.pending_deletes:purge_async
        services.pending_deletes:retry_sync
        services.queue:_move_among_own
        services.queue:_send_to_back
    """,
    "runs in a worker or listener, never for a request": """
        services.dispatcher:_send_failure_payload
        services.dispatcher:_clone_entry
        services.dispatcher:_send_one
        services.dispatcher:_dispatch
        services.dispatcher:queue_target_ids
        services.dispatcher:dispatch_once
        services.drying_tick:_send_start
        services.drying_tick:_start_due
        services.file_reaper:_delete
        services.home_assistant:_handle_pause_edge
        services.queue_schedule:run_keep_warm
        services.scanner:run_scan
        services.scanner:run_scan_all_backends
        services.smart_plugs.manager:_run_schedule
        services.smart_plugs.manager:_run_dry_off
        services.status_publisher:StatusPublisher.start
        services.status_publisher:StatusPublisher.stop
    """,
    "moving and renaming files is allowed": """
        api.files:move_file
        api.models:move_model_files
        api.storage_tree:move_folder
        services.library:enqueue_file_moves
    """,
    "slicing is allowed and prints nothing": """
        services.slice_jobs:stop_slice
    """,
    "history and settings of the print log, no file is removed": """
        api.archives_extras:put_purge_settings
        api.prints:create_print
        api.prints:patch_print
        services.archive_settings:_purge
        services.archive_settings:get_purge_async
        services.archive_settings:get_purge
        services.archive_settings:set_purge_async
        services.archive_settings:patch_purge_async
        services.archive_settings:get_purge_stats_async
        services.archive_settings:set_purge_stats
        services.prints:create_print
        services.prints:patch_print
        services.prints:recount_print_counts
        services.prints:recount_print_counts_sync
    """,
    "processing, imports and backups: deletes no library file": """
        api.admin_ops:run_backup
        api.admin_ops:_restore
        api.admin_ops:restore_settings
        api.archives_extras:_publish_photo
        api.imports:retry_import
        api.jobs:retry_job
        services.assembly_views:_enqueue
        services.backup:_run_backends
        services.backup:run_backup
        services.backup:restore_settings
        services.collections:delete_pending
        services.derivatives:publish_file
        services.derivatives:publish_bytes
        services.derivatives:publish_path
        services.imports:_enqueue
        services.imports:start_import
        services.imports:retry_failed_import
        services.imports:start_import_with_options
        services.jobs:retry_job
        services.jobs:_dispatch
        services.jobs:_retry_store_to_backend
        services.jobs:_retry_pipeline_step
        services.jobs:_retry_render_assembly_thumb
        services.jobs:_publish
        services.orcaslicer_plugin:_run_locked
    """,
    "messages, events, sign-in and tests of connections": """
        api.admin_mqtt:_run_test
        api.auth:start_session
        api.home_assistant:_run_mqtt_test
        api.oidc:start
        services.events:publish_job_event_sync
        services.events:publish_job_event
        services.events:print_job_event_payload
        services.events:publish_print_job_event_sync
        services.events:publish_scan_event_sync
        services.events:publish_import_event_sync
        services.events:publish_slice_event_sync
        services.events:publish_event_sync
        services.events:publish_event
        services.log_stream:DropQueueHandler.enqueue
        services.mailer:send
        services.notify.apprise:Apprise.send
        services.notify.bark:Bark.send
        services.notify.base:Provider.send
        services.notify.callmebot:CallMeBot.send
        services.notify.delivery:send_message
        services.notify.discord:Discord.send
        services.notify.email:Email.send
        services.notify.email:Email._send_server
        services.notify.homeassistant:HomeAssistant.send
        services.notify.ntfy:Ntfy.send
        services.notify.pushover:Pushover.send
        services.notify.telegram:Telegram.send
        services.notify.webhook:Webhook.send
        services.oidc:start_login
        services.smart_plugs.drivers:MqttDriver._publish
        services.spoolman:_run
        services.two_factor:send_email_otp
    """,
    "removes something else than a file, model, profile or recipe": """
        api.admin:delete_user
        api.admin:delete_group
        api.admin_oidc:delete_provider
        api.categories:delete_category
        api.external_links:delete_external_link
        api.finance:delete_cost_center
        api.home_assistant:delete_link
        api.housekeeping:delete_supplier
        api.housekeeping:delete_sensor
        api.housekeeping:delete_location
        api.housekeeping:delete_catalog
        api.kprofiles:delete_note
        api.kprofiles:delete_spool_kprofile
        api.maintenance:delete_task
        api.materials:delete_material
        api.notes:delete_note
        api.notifications:delete_channel
        api.notifications:delete_template
        api.pipelines:delete_pipeline
        api.printer_ops:delete_ams_label
        api.projects:delete_item
        api.settings:delete_storage_backend
        api.settings:delete_bambu_auth
        api.settings:delete_printables_auth
        api.settings:delete_api_token
        api.smart_plugs:delete_plug
        api.spools:delete_spool
        api.spools_bulk:bulk_delete
        api.tags:bulk_delete_tags
        api.tags:delete_tag
        api.virtual_printers:delete_virtual_printer
        services.categories:delete_category
        services.library:delete_note
        services.materials:delete_material
        services.projects:delete_item
        services.storage_backends:delete_backend
        services.storage_backends:delete_backend_sync
        services.tags:delete_tag
        services.tags:bulk_delete
    """,
}
EXEMPT = {name: reason for reason, names in _EXEMPT.items() for name in names.split()}

_NAME = re.compile(
    r"(delete|purge|trash|enqueue|dispatch|print(?!abl))(_|s?$)"
    r"|^_?(retry|review|move|start|run|stop|pause|resume|send|publish|queue|restore|command)(_|$)"
)
_QUEUE_ROWS = {"PrintQueueEntry", "PrintJob", "PrintBatch"}
_SINKS = {"command_channel", "queue_sync", "queue_async"}
_KEPT = {"File", "Model", "SlicerProfile", "PrintRecipe"}


def _last(node: ast.expr) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _acts(fn: ast.AST) -> bool:
    """Makes a queue row or print job, talks to a printer, or deletes."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            name = _last(node.func)
            if name in _QUEUE_ROWS | _SINKS:
                return True
            if name == "delete" and node.args and _last(node.args[0]) in _KEPT:
                return True
        if isinstance(node, ast.Attribute) and _last(node.value) == "send_to_printer":
            return True
    return False


def _guards(fn: ast.AST) -> bool:
    return any(isinstance(n, ast.Call) and _last(n.func) == "deny_over_mcp" for n in ast.walk(fn))


def _functions() -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    found = {}
    for package in SCANNED:
        for path in sorted((APP / package).rglob("*.py")):
            module = ".".join(path.relative_to(APP).with_suffix("").parts)
            tree = ast.parse(path.read_text())
            scopes = [("", tree.body)] + [
                (f"{c.name}.", c.body) for c in tree.body if isinstance(c, ast.ClassDef)
            ]
            for prefix, body in scopes:
                for fn in body:
                    if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                        found[f"{module}:{prefix}{fn.name}"] = fn
    return found


def test_every_printing_queueing_or_deleting_service_is_listed():
    functions = _functions()
    looks = {
        key
        for key, fn in functions.items()
        if _NAME.search(key.split(":")[1].split(".")[-1]) or _acts(fn)
    }
    assert looks - GUARDED - set(EXEMPT) == set(), "guard it, or exempt it with a reason"
    assert {k for k, fn in functions.items() if _guards(fn)} == GUARDED
    assert set(EXEMPT) - looks == set(), "stale exemptions"


def _refused(name: str):
    module, fn_name = name.split(":")
    fn = getattr(import_module(f"app.{module}"), fn_name)
    params = inspect.signature(fn).parameters.values()
    required = [p for p in params if p.default is p.empty and p.kind != p.VAR_KEYWORD]
    args = [None for p in required if p.kind != p.KEYWORD_ONLY]
    return fn, args, {p.name: None for p in required if p.kind == p.KEYWORD_ONLY}


@pytest.mark.parametrize("name", sorted(GUARDED))
async def test_guarded_service_refuses_over_mcp(name):
    fn, args, kwargs = _refused(name)
    with mcp_guard.over_mcp(mcp_guard.Origin("key")), pytest.raises(HTTPException) as exc:
        out = fn(*args, **kwargs)
        if inspect.isawaitable(out):
            await out
    assert exc.value.status_code == 403


async def test_flag_follows_threads_and_run_sync_and_ends():
    with mcp_guard.over_mcp(mcp_guard.Origin("key", 1, "k")):
        with pytest.raises(HTTPException):
            await anyio.to_thread.run_sync(mcp_guard.deny_over_mcp)
        async with AsyncSession() as db:
            with pytest.raises(HTTPException):
                await db.run_sync(lambda _: mcp_guard.deny_over_mcp())
    mcp_guard.deny_over_mcp()
    assert mcp_guard.current_origin() == mcp_guard.Origin()
