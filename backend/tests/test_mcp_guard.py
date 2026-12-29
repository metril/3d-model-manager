"""Nothing reached over MCP may print, queue, control a printer or delete.

``GUARDED`` is every service that starts with ``deny_over_mcp()``. A new
function that looks like one of those must be added to it, or to ``EXEMPT``
with the reason it is safe.

The scan reads the code, so it is a net and not a proof: raw SQL
(``text("DELETE ...")``) and writes through other names are not seen.
"""

from __future__ import annotations

import ast
import inspect
import re
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path

import anyio
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import File, Model, Revision
from app.models.enums import BlobFormat, BlobKind
from app.services import library, mcp_guard

APP = Path(__file__).parents[1] / "app"
SCANNED = ("api", "services")

GUARDED = set(
    [
        "services.hardware_imports:delete_mapping",
        "services.hardware_imports:remove",
        "services.hardware_imports:remove_kind",
        "services.hardware_imports:undo",
        "api.admin:put_printer_access",
        "api.admin_ops:run_backup",
        "api.admin_mqtt:put_relay",
        "api.oauth:remove_connection",
        "services.oauth:_remove",
        "services.oauth:exchange_code",
        "services.oauth:remove_user_grants",
        "api.archives_extras:delete_photo",
        "api.archives_extras:put_purge_settings",
        "api.drying:cancel_schedule",
        "api.drying:create_schedule",
        "api.drying:put_drying_settings",
        "api.finance:delete_cost_center",
        "api.finance:patch_cost_center",
        "api.finance:put_config",
        "api.home_assistant:create_link",
        "api.hardware:delete_hardware",
        "api.hardware:delete_many_hardware",
        "api.hardware:delete_source",
        "api.hardware_stock:delete_stock",
        "api.home_assistant:delete_link",
        "api.home_assistant:patch_link",
        "api.home_assistant:put_ha_settings",
        "api.kprofiles:delete_spool_kprofile",
        "api.kprofiles:put_spool_kprofiles",
        "api.maintenance:set_mode",
        "api.models:bulk_delete_models",
        "api.models:delete_model",
        "api.models:redownload_model",
        "api.models:set_model_cover",
        "api.obico:put_obico_settings",
        "api.obico:put_printer_detection",
        "api.pipelines:create_pipeline",
        "api.pipelines:delete_pipeline",
        "api.pipelines:update_pipeline",
        "api.plate_check:capture_reference",
        "api.plate_check:delete_reference",
        "api.printer_control:run_command",
        "api.printer_ops:delete_sd",
        "api.printer_ops:post_ams_restore",
        "api.printer_ops:print_sd",
        "api.printers:_publish_command",
        "api.printers:create_printer",
        "api.printers:delete_printer",
        "api.printers:firmware_upload",
        "api.printers:set_slot",
        "api.printers:update_printer",
        "api.profiles:delete_profile",
        "api.profiles:delete_recipe",
        "api.schedules:put_job",
        "api.schedules:put_timezone",
        "api.schedules:run_job_now",
        "api.server_settings:put_server_settings",
        "api.settings:create_storage_backend",
        "api.settings:delete_storage_backend",
        "api.settings:migrate_library_to_backend",
        "api.settings:migrate_storage_settings",
        "api.settings:put_app_settings",
        "api.settings:put_storage_settings",
        "api.settings:set_default_storage_backend",
        "api.settings:update_storage_backend",
        "api.smart_plugs:create_plug",
        "api.smart_plugs:delete_plug",
        "api.smart_plugs:put_plug",
        "api.virtual_printers:create_virtual_printer",
        "api.virtual_printers:delete_virtual_printer",
        "api.virtual_printers:update_virtual_printer",
        "printers.base:request_command_sync",
        "services.app_config:set_app_config",
        "services.app_config:set_app_config_sync",
        "services.archive_blobs:delete_archives",
        "services.archive_purge:run_purge",
        "services.archive_sources:clear",
        "services.ops_settings:set_ops_config",
        "services.backup:restore_settings",
        "services.archive_settings:set_purge_async",
        "services.archive_settings:set_confirm_async",
        "services.archive_settings:patch_purge_async",
        "services.batches:create_batch",
        "services.batches:delete_batch",
        "services.batches:dispatch_batch",
        "services.batches:enqueue_plates",
        "services.batches:patch_batch",
        "services.batches:ungroup_batch",
        "services.billing:retry_over_budget",
        "services.blob_sweep:run_locked",
        "services.drying_settings:set_drying_config",
        "services.ha_config:set_ha_config",
        "services.hardware:delete",
        "services.hardware:delete_many",
        "services.hardware_cad:remove",
        "services.hardware:delete_source",
        "services.hardware_stock:delete",
        "services.guide_builds:finish",
        "services.guide_builds:put",
        "services.guide_builds:undo",
        "services.library:_hard_delete_file_row",
        "services.library:bulk_hard_delete_models",
        "services.library:delete_file",
        "services.library:hard_delete_model",
        "services.library:try_delete_duplicate_copy",
        "services.mqtt_relay_config:set_relay_config",
        "services.obico:put_config",
        "services.obico:put_printer",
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
        "services.queue_preheat:set_preheat_config",
        "services.queue_schedule:send_command",
        "services.queue_settings:set_queue_config",
        "services.server_config:set_server_config",
        "services.smart_plugs.manager:command",
        "services.spool_csv:apply",
        "services.spool_inventory:assign_slot",
        "services.storage_backends:create_backend",
        "services.storage_backends:create_backend_sync",
        "services.storage_backends:set_default_backend",
        "services.storage_backends:set_default_backend_sync",
        "services.revision_delete:auto_purge_sync",
        "services.revision_delete:purge",
        "services.revision_delete:restore",
        "services.revision_delete:trash_older",
        "services.revision_delete:trash_revision",
        "services.storage_backends:update_backend",
        "services.storage_backends:update_backend_sync",
        "services.storage_config:set_active_config",
        "services.storage_config:set_active_config_sync",
        "services.trash:auto_purge_sync",
        "services.trash:move_to_trash",
        "services.trash:purge",
        "services.trash:purge_all",
        "services.trash:purge_model_sync",
        "services.trash:restore",
    ]
)
# Refuse only what replaces something that exists.
CONDITIONAL = set(
    [
        "api.archives_extras:timelapse_process",
        "api.uploads:receive_upload",
        "services.archive_sources:_attach",
        "services.cloud_presets:_upsert_once",
        "services.library:finalize_upload",
        "services.slice_jobs:create_job",
        "services.slicer_intake:resolve_and_attach_sync",
        "services.slicer_profiles:upsert_profiles",
    ]
)

_EXEMPT: dict[str, str] = {
    "hardware imports: adds to the shared catalogue, overwrites and removes nothing": """
        api.ext_library_hardware:cancel_import
        api.ext_library_hardware:resume_import
        api.hardware_import:cancel_import
        api.hardware_import:resume_import
        services.hardware_export:build
        services.hardware_imports:apply
        services.hardware_imports:cancel
        services.hardware_imports:create_from_library
        services.hardware_imports:resume
    """,
    "rows of an assembly guide, which update_assembly_guide is for": """
        services.guide_store:drop_steps
        services.guide_store:drop_uses
        services.guides:_Change.delete_steps
        services.guides:_Change.forget
        services.guides:_Change.move_step
        services.guides:replace_guide
    """,
    "the caller's own progress ticks on a guide; session only": """
        services.guide_progress:reset
        services.guide_progress:tick
    """,
    "a comment on a guide; session only": """
        api.guides:delete_comment
        services.guide_comments:remove
    """,
    "works out a price; changes nothing": """
        services.guide_builds:_run_price
    """,
    "forgets what a sliced file's plates held once the scanner finds it changed": """
        services.file_parts:forget_sync
    """,
    "resets a count of readings that never ended; nothing is deleted": """
        services.file_parts:retry
    """,
    "a project's bill of materials, filled from a guide; session only": """
        services.projects:add_from_guide
    """,
    "queues a key expiry notification; touches no print or queue entry": """
        services.key_expiry:_run
        services.key_expiry:_send
        services.key_expiry:run_due
    """,
    "a library scan's own run state, or the colour catalogue": """
        api.housekeeping:update_catalog
        api.scan:trigger_scan
        tasks.scan:schedule_scan_library
    """,
    "removes only its own temporary, staged or cached files": """
        services.hardware_cad:archive
        api.archive_gcode:printer_file_gcode
        api.archives_extras:_slot_mutation
        api.archives_extras:_stage_upload
        api.combine:_copy_to_temp
        api.combine:file_objects
        api.combine:orient_files
        api.files:_resolve_gcode_member
        api.files:_spool_to_temp_file
        api.files:_stream_gcode_member
        api.printer_control:_active_objects
        api.printer_ops:download_sd
        api.slicer:intake
        services.archive_sources:_stage_library_file
        services.archive_sources:store_path
        services.bed_fit:_local_3mf
        services.file_reaper:_requeue_waiting
        services.file_reaper:_sweep_spool
        services.firmware:download_image
        services.layer_timelapse:keep_for_history
        services.orcaslicer_plugin:_install_blocking
        services.orcaslicer_provision:_atomic
        services.orcaslicer_provision:_write
        services.orcaslicer_sessions:_copy_in
        services.orcaslicer_sessions:_create
        services.projects:add_attachment
        services.spool:discard
        services.spool:stream_to_spool
    """,
    "only reads, computes or names a channel": """
        services.printer_status:overlay_hold_flags
        api.archives:reprint_archive
        api.archives:require_print_access
        api.archives_extras:_purge_cfg
        api.archives_extras:_purge_next_run
        api.archives_extras:get_purge_settings
        api.archives_extras:purge_preview
        api.archives_extras:purge_stats
        api.ext_v2:list_print_jobs
        api.obico:_can_print
        api.obico:_run_checks
        api.print_flow:plan_print
        api.print_jobs:get_print_job
        api.print_jobs:list_print_jobs
        api.prints:list_prints
        api.queue:review_inbox
        api.queue:review_inbox_count
        api.trash:list_trash
        printers.base:command_channel
        services.archive:_find_same_print
        services.hms:decode_print_error
        services.library:move_target_clash
        services.pending_deletes:_folds
        services.permissions:can_print_async
        services.permissions:can_print_sync
        services.print_plan:_can_print
        services.printer_overview:total_print_hours
        services.printer_state:dispatch_idle
        services.printer_stream:fingerprint
        services.prints:_get_print_or_404
        services.prints:list_prints
        services.prints:visible_prints
        services.queue:_to_out
        services.queue:review_inbox
        services.queue:review_inbox_count
        services.review:review_printers
        services.smart_plugs.manager:_print_ended_since_on
        services.smart_plugs.manager:_queue_targets
        services.smart_plugs.manager:_queue_wanted
        services.stats:_recent_prints
        services.trash:list_trash
        tasks.slicing:queue_job_id
    """,
    "only calls a guarded service": """
        api.ext_library_guides:delete_hardware
        api.hardware:delete_hardware_file
        api.uploads:upload_file
        services.slicer_intake:resolve_and_attach
        api.archives_extras:put_confirm_settings
        api.admin_ops:restore_settings
        api.admin_ops:put_ops_settings
        api.admin_ops:_restore
        api.archives:delete_archive
        api.archives_extras:_run
        api.archives_extras:purge_run
        api.batches:delete_batch
        api.batches:dispatch_batch
        api.ext_v2:_command
        api.ext_v2:cancel
        api.ext_v2:enqueue
        api.ext_v2:start_print
        api.ext_v2:start_slice
        api.files:delete_file
        api.revisions:delete_older_revisions
        api.revisions:delete_revision
        api.kprofiles:delete_kprofile
        api.pipelines:run_pipeline
        api.print_flow:send_print
        api.printer_control:clear_plate
        api.printers:pause_printer
        api.printers:resume_printer
        api.printers:start_print
        api.printers:stop_printer
        api.prints:delete_print
        api.projects:delete_attachment
        api.projects:delete_project
        api.projects:queue_remaining
        api.queue:cancel_schedule
        api.queue:cancel_slice
        api.queue:enqueue
        api.queue:enqueue_plates
        api.queue:move_entry
        api.queue:remove_entry
        api.queue:resume_printer_queue
        api.queue:retry_entry
        api.queue:review_entry
        api.queue:start_entry
        api.queue_settings:put_preheat_settings
        api.queue_settings:put_queue_settings
        api.slice_jobs:start_slice
        api.smart_plugs:_command
        api.spools_bulk:bulk_delete
        api.trash:purge
        api.trash:purge_all
        api.trash:restore
        api.trash:purge_revisions
        api.trash:restore_revisions
        api.hardware_import:delete_import
        api.hardware_import:delete_mapping
        api.hardware_import:delete_pack_kind
    """,
    "helper of a guarded or allowed service, never a way in": """
        services.archive_blobs:unlink_all
        services.billing:reserve
        services.billing:transfer
        services.queue:_append_position
        services.queue:_take_first_slot
        api.printers:_hold_pinned_work
        api.schedules:_put_job
        services.archive_blobs:release_blobs
        services.assembly_files:forget_file
        services.assembly_files:rename_file
        services.assembly_views:remove_images
        services.batches:_enqueue_plates_into
        services.batches:_remove_new_entries
        services.billing:release
        services.blob_sweep:sweep
        services.library:_forget_pending_deletes
        services.pending_deletes:_purge_one
        services.pending_deletes:delete_collecting
        services.pending_deletes:delete_temp
        services.pending_deletes:purge
        services.pending_deletes:purge_async
        services.pending_deletes:queue_async
        services.pending_deletes:queue_sync
        services.pending_deletes:retry_sync
        services.prints:_release
        services.prints:_remove_run
        services.queue:_change_printer
        services.queue:_move_among_own
        services.queue:_send_to_back
        services.slicer_history:_prune
        services.tags:_merge_into
        services.tags:_replace
        services.trash:_hold_queue_entries
        services.trash:_release_queue_entries
        services.revision_delete:_move_references
        services.revision_delete:_check_purge
        services.revision_delete:_purge_rows
        services.revision_delete:_discard_local
        services.revision_delete:_trash
        services.hardware_imports:_fetch
        services.hardware_imports:_new
        services.hardware_imports:_queue
        services.hardware_imports:_reread
        services.hardware_imports:_run
        services.hardware_imports:_start
        services.hardware_import.run:_reindex
        services.hardware_import.run:_run_of
        services.hardware_import.run:_take_back_note
        services.hardware_import.run:_take_back_stock
        services.hardware_import.run:_undo_batch
        tasks.assembly_views:queue_import_cad
        services.hardware_import.differences:_put_back
        services.hardware_import.differences:_replace
        services.hardware_import.run:forget
        services.hardware_import.run:undo
    """,
    "runs in a worker, listener or at startup, never for a request": """
        services.layer_timelapse:sweep_kept
        tasks.assembly_views:render
        tasks.assembly_views:render_step
        tasks.importing:import_from_url
        tasks.orcaslicer_exchange:scan_orcaslicer_exchange
        tasks.pipeline:render_assembly_thumb
        tasks.scan:scan_library
        services.archive:_archive_job
        services.backup:_discard_partial
        services.backup:_prune
        services.blob_parts:forget
        services.dispatcher:_bump_attempt
        services.dispatcher:_clone_entry
        services.dispatcher:_dispatch
        services.dispatcher:_reconcile
        services.dispatcher:_send_failure_payload
        services.dispatcher:_send_one
        services.dispatcher:dispatch_once
        services.dispatcher:plate_gate
        services.dispatcher:queue_target_ids
        services.drying_tick:_send_start
        services.drying_tick:_start_due
        services.drying_tick:tick
        services.file_reaper:_delete
        services.home_assistant:_handle_pause_edge
        services.layer_timelapse:clear
        services.layer_timelapse:release_camera
        services.object_assets:_clear_object_glbs
        services.orcaslicer_plugin:_remove_old_dirs
        services.orcaslicer_proxy:sync
        services.queue_schedule:release_abandoned_preheats
        services.queue_schedule:run_keep_warm
        services.queue_schedule:skip_previous_failed
        services.scanner:run_scan
        services.scanner:run_scan_all_backends
        services.smart_plugs.manager:_run_dry_off
        services.smart_plugs.manager:_run_schedule
        services.spool_inventory:_clear_auto_usage
        services.spool_inventory:auto_assign_from_trays
        services.status_publisher:StatusPublisher.start
        services.status_publisher:StatusPublisher.stop
        tasks.archive:archive_print
        tasks.archive:archive_sweep
        tasks.archive:purge
        tasks.auth:sweep_ephemeral
        tasks.dispatch:dispatch_queue
        tasks.notify:deliver_pending
        tasks.notify:send_one
        tasks.obico:prune
        tasks.pipeline:reap_stuck_jobs
        tasks.scheduler:dispatch_scheduled
        tasks.schedules:gate
        tasks.schedules:run_job
        tasks.schedules:send_run
        tasks.sensors:prune
        tasks.slicer_watch:scan_slicer_watch
        tasks.slicing:sweep_stuck_slice_jobs
        tasks.trash:purge_expired
        services.hardware_import.run:apply
        tasks.hardware_import:run_import
        tasks.hardware_import:sweep
        tasks.hardware_import:queue
    """,
    "queued only by a route that is itself guarded when it destroys": """
        tasks.importing:redownload_model
        tasks.media:timelapse_edit
        tasks.migrate:migrate_storage
        tasks.printing:send_to_printer
        tasks.relocate:relocate_all_models
    """,
    "an upload under the same name replaces the file, as it always did; with other bytes "
    "goes only the pack's note about the old ones, no file or part": """
        services.hardware_cad:upload
    """,
    "processing a stored or new file: adds, and replaces only its own output": """
        services.hardware_cad:queue
        services.part_holes:_queue
        tasks.assembly_views:render_step_hw
        tasks.assembly_views:requeue_hardware_cad
        tasks.relocate:copy_model_file
        api.combine:combine_files
        services.blob_parts:release
        services.jobs:create_job
        services.library:queue_sidecar
        services.pending_deletes:remove_own_write
        tasks.ingest:store_to_backend
        tasks.pipeline:backfill_glb_orientation
        tasks.pipeline:backfill_parts
        tasks.pipeline:backfill_plates
        tasks.pipeline:backfill_sliced_sniff
        tasks.pipeline:maybe_enqueue_assembly_async
        tasks.pipeline:maybe_enqueue_assembly_sync
        tasks.pipeline:requeue_missing_assembly
        tasks.pipeline:requeue_missing_blob
        tasks.pipeline:start_pipeline_sync
        tasks.slicing:slice_file
        tasks.slicing:slice_job
    """,
    "moving and renaming files is allowed": """
        services.file_ops:move_files
        services.library:dispatch_file_moves
        api.files:move_file
        api.models:move_model_files
        api.storage_tree:move_folder
        services.library:enqueue_file_moves
        tasks.relocate:move_model_files
        tasks.relocate:move_storage_folder
        tasks.relocate:relocate_model_storage
    """,
    "editing model metadata, tags and CAD marks is what the tools are for": """
        services.file_ops:set_cover
        api.ext_library:create_model
        api.ext_library:update_model
        api.ext_v2:create_model
        api.models:create_model
        api.models:patch_model
        api.tags:bulk_delete_tags
        api.tags:delete_tag
        api.tags:remove_tag
        api.tags:set_model_file_tags
        api.tags:set_model_tags
        services.design_sources:put_design_source
        services.layout:write_sidecar
        services.library:bulk_update_models
        services.library:create_imported_model_sync
        services.library:create_model
        services.library:patch_model
        services.library:remove_tag_from_model
        services.library_ops:create_model
        services.library_ops:update_model
    """,
    "editing profiles and slicing are allowed and print nothing": """
        api.profiles:restore_profile_version
        api.profiles:restore_recipe_version
        services.profile_ops:restore
        services.profile_ops:restore_for_person
        services.profile_ops:update_settings
        services.recipe_ops:_restore
        services.recipe_ops:restore_for_person
        api.profiles:create_recipe_from_file_settings
        api.profiles:update_profile_settings
        api.slice_jobs:cancel_slice_job
        services.queue:requeue_retargeted
        services.slice_jobs:cancel_job
        services.slice_jobs:stop_slice
        services.slicer_client:SlicerClient.cancel
    """,
    "the print log and links kept with models: no file is removed": """
        api.archives:_set_model
        api.external_links:create_external_link
        api.external_links:delete_external_link
        api.external_links:update_external_link
        api.files:create_slicer_link
        api.prints:create_print
        api.prints:patch_print
        services.archive_settings:_purge
        services.archive_settings:get_purge
        services.archive_settings:get_purge_async
        services.archive_settings:get_purge_stats_async
        services.archive_settings:set_purge_stats
        services.prints:create_print
        services.prints:patch_print
        services.prints:recount_print_counts
        services.prints:recount_print_counts_sync
    """,
    "processing, imports and backups: deletes no library file": """
        api.archives_extras:_publish_photo
        api.collections:set_collection_mode
        api.finance:create_cost_center
        api.housekeeping:reset_catalog
        api.imports:retry_import
        api.jobs:retry_job
        api.settings:put_import_tokens_settings
        services.assembly_views:_enqueue
        services.backup:_run_backends
        services.backup:run_backup
        services.collections:delete_pending
        services.collections:set_mode
        services.collections:unfollow
        services.derivatives:publish_bytes
        services.derivatives:publish_file
        services.derivatives:publish_path
        services.imports:_enqueue
        services.imports:retry_failed_import
        services.imports:start_import
        services.imports:start_import_with_options
        services.jobs:_dispatch
        services.jobs:_publish
        services.jobs:_retry_pipeline_step
        services.jobs:_retry_render_assembly_thumb
        services.jobs:_retry_store_to_backend
        services.jobs:retry_job
        services.orcaslicer_plugin:_run_locked
        services.remote_collections:replace_list_items
        services.remote_collections:replace_list_items_sync
        services.remote_collections:replace_site_cache
        services.remote_collections:replace_site_cache_sync
    """,
    "stock, spool tracking and filament calibration caches: nothing is sent": """
        api.spool_forecast:put_config
        api.spoolman:put_settings
        api.spoolman:unlink
        api.spools_bulk:replace_spool_suppliers
        services.camera_state:aremove_viewer
        services.camera_state:clear_status
        services.camera_state:keep_job_frame
        services.camera_state:remove_viewer
        services.ha_entities:clear_cache
        services.kprofiles:clear_printer_skips_async
        services.kprofiles:clear_tray_flags
        services.kprofiles:clear_tray_flags_async
        services.pending_deletes:_remove_probe
        services.pending_deletes:shares_folder
        services.spoolman:set_config
        services.stock_forecast_db:set_config
        services.storage_probe:probe_backend
    """,
    "accounts, sign-in, notifications, messages and connection tests": """
        api.admin:delete_group
        api.admin:delete_user
        api.admin:patch_user
        api.admin:put_members
        api.admin:reset_password
        api.admin_mqtt:_run_test
        api.auth:change_password
        api.auth:logout
        api.auth:start_session
        api.home_assistant:_run_mqtt_test
        api.notifications:delete_channel
        api.notifications:delete_template
        api.notifications:patch_notify_settings
        api.oidc:start
        api.two_factor:_pre_auth_user
        api.two_factor:totp_disable
        api.two_factor:totp_enable
        api.two_factor:totp_setup
        api.two_factor:verify
        services.api_tokens:revoke
        services.bambu_auth:clear_bambu_auth
        services.bambu_auth:clear_refresh_failed
        services.events:print_job_event_payload
        services.events:publish_event
        services.events:publish_event_sync
        services.events:publish_import_event_sync
        services.events:publish_job_event
        services.events:publish_job_event_sync
        services.events:publish_print_job_event_sync
        services.events:publish_scan_event_sync
        services.events:publish_slice_event_sync
        services.log_stream:DropQueueHandler.enqueue
        services.login_throttle:clear
        services.mailer:send
        services.notify.apprise:Apprise.send
        services.notify.bark:Bark.send
        services.notify.base:Provider.send
        services.notify.callmebot:CallMeBot.send
        services.notify.delivery:send_message
        services.notify.discord:Discord.send
        services.notify.email:Email._send_server
        services.notify.email:Email.send
        services.notify.hms_dedup:set_settings
        services.notify.homeassistant:HomeAssistant.send
        services.notify.ntfy:Ntfy.send
        services.notify.pushover:Pushover.send
        services.notify.telegram:Telegram.send
        services.notify.webhook:Webhook.send
        services.oidc:start_login
        services.oidc:sync_groups
        services.orca_cloud:save_state
        services.printables_auth:clear_printables_auth
        services.smart_plugs.drivers:MqttDriver._publish
        services.spoolman:_run
        services.two_factor:fail_token
        services.two_factor:send_email_otp
        services.two_factor:wipe_user_2fa
        tasks.mail:send_mail
    """,
    "removes something else than a file, model, profile or recipe": """
        api.admin_oidc:delete_provider
        api.categories:delete_category
        api.housekeeping:delete_catalog
        api.housekeeping:delete_location
        api.housekeeping:delete_sensor
        api.housekeeping:delete_supplier
        api.kprofiles:delete_note
        api.maintenance:delete_task
        api.materials:delete_material
        api.notes:delete_note
        api.printer_ops:delete_ams_label
        api.projects:delete_item
        api.settings:delete_api_token
        api.settings:delete_bambu_auth
        api.settings:delete_printables_auth
        api.spools:delete_spool
        services.categories:delete_category
        services.library:delete_note
        services.materials:delete_material
        services.projects:delete_item
        services.storage_backends:delete_backend
        services.storage_backends:delete_backend_sync
        services.tags:bulk_delete
        services.tags:delete_tag
    """,
}
EXEMPT = {name: reason for reason, names in _EXEMPT.items() for name in names.split()}

_NAME = re.compile(
    r"(delete|purge|trash|enqueue|dispatch|print(?!abl)|remove|release|requeue|cancel|replace"
    r"|clear|overwrite)(_|s?$)"
    r"|^_?(retry|review|move|start|run|stop|pause|resume|send|publish|queue|restore|command)(_|$)"
    r"|^_?(set|put|patch|update|create)_\w*(config|settings|printer|plug|relay|timezone|job$|mode"
    r"|pipeline|link|access|center|kprofiles|cover|slot|schedule|detection|backend)"
)
_QUEUE_ROWS = {"PrintQueueEntry", "PrintJob", "PrintBatch"}
_SINKS = {"command_channel", "queue_sync", "queue_async"}
_SESSIONS = re.compile(r"^(s|\w*(db|sess|session)\w*|__table__|\w+_tags)$")
_BACKENDS = re.compile(r"^(backend|be|dest|a|\w+_backend)$")
# Queue-entry (and printer) fields that decide whether or when something runs.
_RUNS = {
    "manual_start",
    "review_state",
    "hold_reason",
    "scheduled_at",
    "position",
    "awaiting_plate_clear",
    "released_at",
    "deleted_at",
}
_ENTRIES = {"e", "entry", "item", "queued"}


def _last(node: ast.expr) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _queue_state(node: ast.expr) -> bool:
    """A queue state, by name or as text."""
    return isinstance(getattr(node, "value", None), str) or any(
        isinstance(n, ast.Name) and n.id == "QueueState" for n in ast.walk(node)
    )


def _writes(field: str, value: ast.expr) -> bool:
    return field in _RUNS or (field == "state" and _queue_state(value))


def _removes(node: ast.Call) -> bool:
    name = _last(node.func)
    receiver = _last(node.func.value) if isinstance(node.func, ast.Attribute) else ""
    if name in ("unlink", "rmtree") or (name == "remove" and receiver == "os"):
        return True
    if any(isinstance(a, ast.Attribute) and a.attr == "delete" for a in node.args):
        return True  # run_sync(db.delete, row)
    return name == "delete" and bool(
        isinstance(node.func, ast.Name)  # SQL delete(...)
        or _SESSIONS.match(receiver)
        or _BACKENDS.match(receiver)
    )


def _acts(fn: ast.AST) -> bool:
    """Makes, changes or releases a queue row or print job, talks to a printer,
    deletes a row or file, or writes to storage."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            name = _last(node.func)
            receiver = _last(node.func.value) if isinstance(node.func, ast.Attribute) else ""
            if name in _QUEUE_ROWS | _SINKS or _removes(node):
                return True
            if name == "write" and _BACKENDS.match(receiver):
                return True
            if name == "update" and any(_last(a) == "PrintQueueEntry" for a in node.args):
                return True
            if name == "setattr" and len(node.args) == 3:
                target, field, value = node.args
                if isinstance(field, ast.Constant):
                    if _writes(field.value, value):
                        return True
                elif _last(target) in _ENTRIES:
                    return True
            for kw in node.keywords:
                named = not isinstance(kw.value, ast.Constant) and _queue_state(kw.value)
                if kw.arg == "released_at" or (kw.arg == "state" and named):
                    return True
                if name == "values" and _writes(kw.arg or "", kw.value):
                    return True
                if kw.arg == "replace" and getattr(kw.value, "value", True) is not False:
                    return True
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(_writes(getattr(t, "attr", ""), node.value) for t in targets):
                return True
        if isinstance(node, ast.Attribute) and _last(node.value) == "send_to_printer":
            return True
    return False


def _guard_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and _last(node.func) == "deny_over_mcp"


def _guards(fn: ast.AST) -> bool:
    """Refuses at once: the first statement after the docstring."""
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    return bool(body) and isinstance(body[0], ast.Expr) and _guard_call(body[0].value)


def _guards_some(fn: ast.AST) -> bool:
    return not _guards(fn) and any(_guard_call(n) for n in ast.walk(fn))


def _defined(path: Path) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(path.read_text())
    scopes = [("", tree.body)] + [
        (f"{c.name}.", c.body) for c in tree.body if isinstance(c, ast.ClassDef)
    ]
    return {
        f"{prefix}{fn.name}": fn
        for prefix, body in scopes
        for fn in body
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
    }


def _module(path: Path) -> str:
    return ".".join(path.relative_to(APP).with_suffix("").parts)


def _imported(package: str) -> set[str]:
    """``module:name`` of what api/ and services/ take from ``package``."""
    used = set()
    for folder in SCANNED:
        for path in (APP / folder).rglob("*.py"):
            tree = ast.parse(path.read_text())
            aliases = {}
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or not node.module:
                    continue
                if node.module == f"app.{package}":
                    aliases |= {a.asname or a.name: f"{package}.{a.name}" for a in node.names}
                elif node.module.startswith(f"app.{package}."):
                    used |= {f"{node.module[4:]}:{a.name}" for a in node.names}
            used |= {
                f"{aliases[n.value.id]}:{n.attr}"
                for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and getattr(n.value, "id", None) in aliases
            }
    return used


def _functions() -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every function of api/ and services/."""
    return {
        f"{_module(path)}:{name}": fn
        for folder in SCANNED
        for path in sorted((APP / folder).rglob("*.py"))
        for name, fn in _defined(path).items()
    }


def _entry_points() -> dict[str, tuple[ast.AST, bool]]:
    """Celery tasks, and what a request imports from tasks/ and printers/, with
    whether each acts, itself or through a function of its own module."""
    wanted = _imported("tasks") | _imported("printers")
    found = {}
    for folder in ("tasks", "printers"):
        for path in sorted((APP / folder).rglob("*.py")):
            defined = _defined(path)
            acting = {n for n, fn in defined.items() if _acts(fn) or _NAME.search(n)}
            grew = True
            while grew:
                more = {
                    n
                    for n, fn in defined.items()
                    if n not in acting and any(_last(x) in acting for x in ast.walk(fn))
                }
                grew = bool(more)
                acting |= more
            for name, fn in defined.items():
                key = f"{_module(path)}:{name}"
                task = any(
                    isinstance(d, ast.Call) and _last(d.func) == "task" for d in fn.decorator_list
                )
                if task or key in wanted:
                    found[key] = (fn, name in acting)
    return found


def _looks() -> tuple[dict[str, ast.AST], set[str]]:
    functions = _functions()
    looks = {
        key
        for key, fn in functions.items()
        if _NAME.search(key.split(":")[1].split(".")[-1]) or _acts(fn)
    }
    for key, (fn, acts) in _entry_points().items():
        functions[key] = fn
        if acts:
            looks.add(key)
    return functions, looks


def test_every_printing_queueing_or_deleting_service_is_listed():
    functions, looks = _looks()
    listed = GUARDED | CONDITIONAL | set(EXEMPT)
    assert looks - listed == set(), "guard it, or exempt it with a reason"
    assert {k for k, fn in functions.items() if _guards(fn)} == GUARDED
    assert {k for k, fn in functions.items() if _guards_some(fn)} == CONDITIONAL
    assert set(EXEMPT) - looks == set(), "stale exemptions"


@pytest.mark.parametrize(
    "source",
    [
        "async def remove_file(db, f):\n    await db.delete(f)",
        "def release_entry(e):\n    e.released_at = now()",
        "def requeue(e):\n    e.state = QueueState.READY",
        "def overwrite(backend, key):\n    backend.write(key, [])",
        "def a(e):\n    e.manual_start = False",
        "def a(e):\n    e.review_state = ok",
        "def a(e):\n    e.hold_reason = None",
        "def a(e):\n    e.scheduled_at = None",
        "def a(e):\n    e.position = 0",
        "def a(e):\n    e.state = 'ready'",
        "def a(p):\n    p.awaiting_plate_clear = False",
        "def a(m):\n    m.deleted_at = now()",
        "def a(db):\n    db.execute(update(PrintQueueEntry).values(copies=2))",
        "def a(db):\n    db.execute(sa.update(Row).values(manual_start=False))",
        "def a(db):\n    db.execute(delete(Row))",
        "def a(e):\n    setattr(e, 'manual_start', False)",
        "def a(entry, k, v):\n    setattr(entry, k, v)",
        "def a(path):\n    path.unlink()",
        "def a(path):\n    shutil.rmtree(path)",
        "def a(path):\n    os.remove(path)",
        "async def a(db, x):\n    await db.run_sync(x.delete, 1)",
        "def a(sync_db, x):\n    sync_db.delete(x)",
        "def a(x, flag):\n    x.save(replace=flag)",
    ],
)
def test_the_scan_sees(source):
    fn = ast.parse(source).body[0]
    assert _acts(fn)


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


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_replacing_an_upload_is_refused_over_mcp(authenticated_client, db_session):
    r = await authenticated_client.post("/api/models", json={"name": "m"})
    assert r.status_code == 201, r.text
    model = await db_session.scalar(select(Model).where(Model.slug == r.json()["slug"]))
    revision = await db_session.get(Revision, model.current_revision_id)

    async def upload(blob_hash: str, replace: bool) -> None:
        await library.finalize_upload(
            db_session,
            model=model,
            revision=revision,
            rel_path="a.stl",
            blob_hash=blob_hash,
            size=1,
            kind=BlobKind.MESH,
            format_=BlobFormat.STL,
            replace=replace,
            created_by_user_id=model.created_by_user_id,
        )

    await upload("1" * 64, False)
    row = await db_session.scalar(select(File))
    row.verified_at = datetime.now(UTC)
    await db_session.commit()
    await db_session.refresh(model)
    await db_session.refresh(revision)
    with mcp_guard.over_mcp(mcp_guard.Origin("key")), pytest.raises(HTTPException) as exc:
        await upload("2" * 64, True)
    assert exc.value.status_code == 403
    await db_session.rollback()
    assert await db_session.scalar(select(File.blob_hash)) == "1" * 64
