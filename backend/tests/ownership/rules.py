"""Every mutating route (and MCP tool) declares who may call it.

A new one fails ``test_routes`` until it is listed here. ``OWNED`` and
``SHARED_ADMIN`` entries also need a case in ``test_owned``.
"""

# Change an item: the person who added it, or an admin.
OWNED = """
POST /api/models/bulk
POST /api/models/bulk-delete
POST /api/models/{slug}/cover
PATCH /api/models/{slug}
DELETE /api/models/{slug}
POST /api/models/{slug}/redownload
POST /api/models/{model_id}/files/move
POST /api/models/{slug}/relocate
POST /api/models/{slug}/combine
POST /api/models/{slug}/orient
POST /api/trash/restore
POST /api/trash/purge
POST /api/trash/revisions/restore
POST /api/trash/revisions/purge
POST /api/models/{model_id}/revisions
POST /api/models/{model_id}/revisions/delete-older
DELETE /api/revisions/{revision_id}
PATCH /api/revisions/{revision_id}/assembly/colors
PUT /api/files/{file_id}/design-source
PUT /api/revisions/{revision_id}/guide
PATCH /api/guide-comments/{comment_id}
DELETE /api/guide-comments/{comment_id}
POST /api/projects/{project_id}/items/from-guide
PATCH /api/hardware/{hardware_id}
DELETE /api/hardware/{hardware_id}
POST /api/hardware/delete
PUT /api/hardware/{hardware_id}/files
DELETE /api/hardware/{hardware_id}/files/{file_id}
PATCH /api/hardware/{hardware_id}/cad
PATCH /api/ext/v2/library/hardware/{hardware_id}
DELETE /api/ext/v2/library/hardware/{hardware_id}
PUT /api/ext/v2/library/hardware/{hardware_id}/files
PATCH /api/ext/v2/library/hardware/{hardware_id}/cad
MCP update_hardware
MCP get_hardware_cad_upload
MCP set_hardware_cad_pose
PATCH /api/hardware-stock/{stock_id}
DELETE /api/hardware-stock/{stock_id}
PATCH /api/hardware/{hardware_id}/sources/{source_id}
DELETE /api/hardware/{hardware_id}/sources/{source_id}
PUT /api/hardware/imports/{import_id}/mapping
POST /api/hardware/imports/{import_id}/apply
POST /api/hardware/imports/{import_id}/cancel
POST /api/hardware/imports/{import_id}/resume
POST /api/hardware/imports/{import_id}/undo
DELETE /api/hardware/imports/{import_id}
DELETE /api/hardware/mappings/{mapping_id}
PUT /api/ext/v2/library/hardware/imports/{import_id}/mapping
POST /api/ext/v2/library/hardware/imports/{import_id}/apply
POST /api/ext/v2/library/hardware/imports/{import_id}/cancel
POST /api/ext/v2/library/hardware/imports/{import_id}/resume
MCP apply_hardware_import
PATCH /api/revisions/{revision_id}/guide
DELETE /api/files/{file_id}
PATCH /api/files/{file_id}
POST /api/files/{file_id}/slice
DELETE /api/slice-jobs/{job_id}
POST /api/models/{model_id}/tags
DELETE /api/models/{model_id}/tags/{name}
PUT /api/models/{model_id}/tags
PUT /api/models/{model_id}/files/tags
PUT /api/uploads
POST /api/jobs/{job_id}/retry
POST /api/reports/duplicates/resolve
POST /api/storage/folders/move
PATCH /api/notes/{note_id}
DELETE /api/notes/{note_id}
PATCH /api/projects/{project_id}
DELETE /api/projects/{project_id}
POST /api/projects/{project_id}/items
POST /api/projects/{project_id}/models
PATCH /api/projects/{project_id}/items/{item_id}
DELETE /api/projects/{project_id}/items/{item_id}
POST /api/projects/{project_id}/archives
POST /api/projects/{project_id}/archives/remove
POST /api/projects/{project_id}/attachments
DELETE /api/projects/{project_id}/attachments/{attachment_id}
POST /api/projects/{project_id}/queue-remaining
PUT /api/projects/{project_id}/tags
PUT /api/projects/{project_id}/attachments/{attachment_id}/tags
PATCH /api/collections/{collection_id}
DELETE /api/collections/{collection_id}
PUT /api/collections/{collection_id}/tags
POST /api/collections/pending/{pending_id}/approve
DELETE /api/collections/pending/{pending_id}
POST /api/imports/dismiss-failed
POST /api/imports/{import_id}/retry
POST /api/imports/{import_id}/dismiss
PATCH /api/prints/{print_id}
DELETE /api/prints/{print_id}
POST /api/archives/{archive_id}/timelapse/process
POST /api/archives/{archive_id}/photos
DELETE /api/archives/{archive_id}/photos/{filename}
PUT /api/archives/{archive_id}/source
DELETE /api/archives/{archive_id}/source
PUT /api/archives/{archive_id}/f3d
DELETE /api/archives/{archive_id}/f3d
POST /api/archives/{archive_id}/sources/link-model
PATCH /api/archives/{archive_id}
PUT /api/archives/{archive_id}/tags
POST /api/archives/{archive_id}/verdict
POST /api/queue/{entry_id}/retry
POST /api/queue/{entry_id}/cancel-slice
DELETE /api/queue/{entry_id}
PATCH /api/queue/{entry_id}
POST /api/queue/{entry_id}/cancel-schedule
PATCH /api/batches/{batch_id}
DELETE /api/batches/{batch_id}
POST /api/batches/{batch_id}/dispatch
POST /api/batches/{batch_id}/ungroup
PUT /api/spools/{spool_id}/kprofiles
DELETE /api/spools/{spool_id}/kprofiles/{printer_id}
PUT /api/spools/{spool_id}/suppliers
POST /api/spools/bulk-update
POST /api/spools/bulk-delete
POST /api/spools/bulk-archive
POST /api/spools/bulk-restore
POST /api/spools/import
POST /api/spools/import/commit
PATCH /api/spools/{spool_id}
DELETE /api/spools/{spool_id}
POST /api/spools/{spool_id}/usage
POST /api/spoolman/link
POST /api/spoolman/unlink
PATCH /api/profiles/{profile_id}/settings
PATCH /api/profiles/{profile_id}
DELETE /api/profiles/{profile_id}
POST /api/profiles/import
POST /api/cloud-presets/{source}/sync
PATCH /api/recipes/{recipe_id}
DELETE /api/recipes/{recipe_id}
POST /api/profiles/{profile_id}/history/{version}/restore
POST /api/recipes/{recipe_id}/history/{version}/restore
PATCH /api/slicer-pipelines/{pipeline_id}
DELETE /api/slicer-pipelines/{pipeline_id}
PATCH /api/ext/v2/queue/{entry_id}
DELETE /api/ext/v2/queue/{entry_id}
POST /api/ext/v2/files/{file_id}/slice
POST /api/ext/v2/models/{model_id}/revisions
PUT /api/ext/v2/uploads
PATCH /api/ext/v2/library/models/{model_id}
POST /api/ext/v2/library/models/{model_id}/versions
PUT /api/ext/v2/library/versions/{version_id}/files
PUT /api/ext/v2/library/files/{file_id}/design-source
PUT /api/ext/v2/library/versions/{version_id}/assembly
PATCH /api/ext/v2/library/versions/{version_id}/assembly/colors
PUT /api/ext/v2/library/versions/{version_id}/guide
PATCH /api/ext/v2/library/versions/{version_id}/guide
MCP update_model
MCP create_version
MCP set_assembly
MCP set_part_colors
MCP update_assembly_guide
MCP set_design_source
MCP save_spool
MCP move_files
MCP copy_file
MCP set_cover
MCP start_slice
MCP cancel_slice
MCP restore_version
"""

# Shared lists: anyone with the permission adds, only admins change or delete.
SHARED_ADMIN = """
PATCH /api/suppliers/{supplier_id}
DELETE /api/suppliers/{supplier_id}
PATCH /api/storage-locations/{location_id}
DELETE /api/storage-locations/{location_id}
PATCH /api/storage-locations/sensors/{sensor_id}
DELETE /api/storage-locations/sensors/{sensor_id}
PATCH /api/color-catalog/{entry_id}
DELETE /api/color-catalog/{entry_id}
PATCH /api/materials/{material_id}
DELETE /api/materials/{material_id}
PUT /api/spools/forecast/config
PUT /api/spools/forecast/sku
"""

# Adds something new (owned by the caller, or to a shared list).
ADD_ONLY = """
POST /api/models
POST /api/revisions/{revision_id}/guide/comments
POST /api/files/{file_id}/recipe-from-settings
POST /api/models/{model_id}/prints
POST /api/notes
POST /api/tags
POST /api/categories
POST /api/materials
POST /api/hardware
POST /api/ext/v2/library/hardware
MCP add_hardware
POST /api/hardware/imports
POST /api/hardware/imports/from-library
PUT /api/hardware/mappings
POST /api/ext/v2/library/hardware/imports
POST /api/ext/v2/library/hardware/imports/from-library
MCP preview_hardware_import
POST /api/hardware/{hardware_id}/sources
POST /api/hardware-stock
POST /api/ext/v2/library/hardware-stock
MCP save_hardware_stock
POST /api/suppliers
POST /api/storage-locations
POST /api/storage-locations/{location_id}/sensors
POST /api/color-catalog
POST /api/spools
POST /api/profiles
POST /api/profiles/{profile_id}/settings/save-as
POST /api/recipes
POST /api/slicer-pipelines
POST /api/imports
POST /api/collections
POST /api/collections/from-url
POST /api/projects
POST /api/projects/from-template/{template_id}
POST /api/projects/{project_id}/create-template
POST /api/queue
POST /api/queue/plates
POST /api/batches
POST /api/ext/v2/queue
POST /api/ext/v2/models
POST /api/ext/v2/imports
POST /api/ext/v2/library/models
POST /api/slicer/intake
POST /api/ext/imports
MCP create_model
MCP create_material
MCP create_category
MCP save_profile
MCP save_recipe
"""

# Uses things (others' included) without changing them.
USE = """
POST /api/hardware/export
POST /api/ext/v2/library/hardware/export
POST /api/files/{file_id}/slicer-link
POST /api/slicer-pipelines/{pipeline_id}/run
POST /api/print/plan
POST /api/print/send
POST /api/archives/{archive_id}/reprint
POST /api/collections/sync
POST /api/spools/labels
POST /api/spools/labels/preview
POST /api/storage-locations/labels
MCP search_models
MCP get_model
MCP list_versions
MCP get_version
MCP list_categories
MCP list_tags
MCP get_parts
MCP get_assembly
MCP get_assembly_image
MCP get_guide_step_image
MCP get_assembly_guide
MCP list_hardware_packs
MCP get_hardware_import
MCP get_hardware_import_upload
PUT /api/revisions/{revision_id}/guide/progress
DELETE /api/revisions/{revision_id}/guide/progress
PUT /api/revisions/{revision_id}/guide/build
POST /api/revisions/{revision_id}/guide/build/finish
POST /api/guide-builds/{build_id}/undo
MCP find_hardware
MCP get_hardware
MCP list_hardware_kinds
MCP get_hardware_file
MCP get_assembly_holes
MCP list_hardware_stock
MCP get_design_source
MCP get_upload_instructions
MCP get_download_url
MCP find_profiles
MCP get_profile
MCP compare_profiles
MCP list_recipes
MCP get_slice
MCP compare_slices
MCP list_spools
MCP list_materials
"""

# The queue reviewer's job.
REVIEW = """
POST /api/queue/{entry_id}/review
POST /api/queue/{entry_id}/start
POST /api/printers/{printer_id}/queue/resume
"""

# Shared equipment: printer access.
PRINTER = """
POST /api/printers/{printer_id}/maintenance
PUT /api/printers/{printer_id}/maintenance/mode
PATCH /api/printers/{printer_id}/maintenance/{task_id}
DELETE /api/printers/{printer_id}/maintenance/{task_id}
POST /api/printers/{printer_id}/maintenance/{task_id}/done
POST /api/plugs/{plug_id}/on
POST /api/plugs/{plug_id}/off
POST /api/printers/{printer_id}/control/temperature
POST /api/printers/{printer_id}/control/fan
POST /api/printers/{printer_id}/control/light
POST /api/printers/{printer_id}/control/speed
POST /api/printers/{printer_id}/control/home
POST /api/printers/{printer_id}/control/jog
POST /api/printers/{printer_id}/control/extrude
POST /api/printers/{printer_id}/control/gcode
POST /api/printers/{printer_id}/control/airduct
POST /api/printers/{printer_id}/control/extruder
POST /api/printers/{printer_id}/control/calibrate
POST /api/printers/{printer_id}/control/hms/clear
POST /api/printers/{printer_id}/hms/clear
POST /api/printers/{printer_id}/control/hms/action
POST /api/printers/{printer_id}/hms/action
POST /api/printers/{printer_id}/control/xcam
POST /api/printers/{printer_id}/control/print-option
POST /api/printers/{printer_id}/control/filament
POST /api/printers/{printer_id}/drying/start
POST /api/printers/{printer_id}/drying/stop
POST /api/printers/{printer_id}/drying/schedules
DELETE /api/drying/schedules/{sid}
POST /api/printers/{printer_id}/clear-plate
POST /api/printers/{printer_id}/skip-objects
POST /api/printers/{printer_id}/kprofiles
DELETE /api/printers/{printer_id}/kprofiles/{setting_id}
POST /api/printers/{printer_id}/kprofiles/select
PUT /api/printers/{printer_id}/kprofiles/{setting_id}/note
DELETE /api/printers/{printer_id}/kprofiles/{setting_id}/note
PUT /api/printers/{printer_id}/ams/{ams_id}/label
DELETE /api/printers/{printer_id}/ams/{ams_id}/label
POST /api/printers/{printer_id}/ams/backup
POST /api/printers/{printer_id}/ams/restore
DELETE /api/printers/{printer_id}/files
POST /api/printers/{printer_id}/files/print
POST /api/printers/{printer_id}/check-plate
POST /api/printers/{printer_id}/plate-references
DELETE /api/printers/{printer_id}/plate-references/{ref_id}
POST /api/printers/{printer_id}/camera/diagnose
POST /api/printers/{printer_id}/print
PUT /api/printers/{printer_id}/slots/{unit}/{slot}
POST /api/printers/{printer_id}/slots/{unit}/{slot}
DELETE /api/printers/{printer_id}/slots/{unit}/{slot}/device
POST /api/printers/{printer_id}/pause
POST /api/printers/{printer_id}/resume
POST /api/printers/{printer_id}/stop
POST /api/printers/{printer_id}/overlay-tokens
DELETE /api/printers/{printer_id}/overlay-tokens/{token_id}
POST /api/printers/{printer_id}/camera/token
POST /api/ext/v2/printers/{printer_id}/camera/token
POST /api/ext/v2/printers/{printer_id}/print
POST /api/ext/v2/printers/{printer_id}/pause
POST /api/ext/v2/printers/{printer_id}/resume
POST /api/ext/v2/printers/{printer_id}/stop
POST /api/ext/v2/printers/{printer_id}/control/{name}
"""

# Server configuration.
SETTINGS = """
POST /api/plugs
PUT /api/plugs/{plug_id}
DELETE /api/plugs/{plug_id}
PUT /api/spoolman/settings
POST /api/spoolman/test
POST /api/spoolman/sync
PUT /api/settings/security
PUT /api/settings/mqtt-relay
POST /api/settings/mqtt-relay/test
PUT /api/admin/schedules/timezone
PUT /api/admin/schedules/jobs/{job_id}
POST /api/admin/schedules/jobs/{job_id}/run
PUT /api/settings/ops
PUT /api/settings/server
POST /api/settings/server/smtp/test
POST /api/settings/server/slicer/test
PUT /api/settings/storage
POST /api/settings/storage/test
POST /api/settings/storage/migrate
POST /api/scan
POST /api/settings/storage/backends
PUT /api/settings/storage/backends/{backend_id}
DELETE /api/settings/storage/backends/{backend_id}
POST /api/settings/storage/backends/{backend_id}/test
POST /api/settings/storage/backends/{backend_id}/default
POST /api/settings/storage/backends/{backend_id}/migrate
PUT /api/settings/import-tokens
PUT /api/settings/app
POST /api/settings/bambu/login
POST /api/settings/bambu/verify
DELETE /api/settings/bambu
POST /api/settings/printables/connect
DELETE /api/settings/printables
PUT /api/settings/obico
POST /api/settings/obico/test
PUT /api/settings/home-assistant
POST /api/settings/home-assistant/test-mqtt
POST /api/settings/home-assistant/test-rest
POST /api/settings/home-assistant/links
PATCH /api/settings/home-assistant/links/{link_id}
DELETE /api/settings/home-assistant/links/{link_id}
POST /api/external-links
PATCH /api/external-links/{link_id}
DELETE /api/external-links/{link_id}
POST /api/printers/discover
POST /api/printers/diagnostic
POST /api/printers/{printer_id}/firmware/upload
PUT /api/printers/{printer_id}/detection
POST /api/printers/{printer_id}/detection/test
POST /api/printers
POST /api/printers/detect-serial
PATCH /api/printers/{printer_id}
DELETE /api/printers/{printer_id}
POST /api/printers/{printer_id}/test
PUT /api/settings/archive_purge
PUT /api/settings/confirm
PUT /api/settings/queue
PUT /api/settings/drying
PUT /api/settings/queue-preheat
POST /api/cloud-presets/orca/device/start
POST /api/cloud-presets/orca/device/poll
DELETE /api/cloud-presets/orca
POST /api/virtual-printers
PATCH /api/virtual-printers/{vp_id}
DELETE /api/virtual-printers/{vp_id}
PATCH /api/notifications/settings
POST /api/notifications/channels
PATCH /api/notifications/channels/{channel_id}
DELETE /api/notifications/channels/{channel_id}
POST /api/notifications/channels/{channel_id}/test
POST /api/notifications/templates/preview
POST /api/notifications/templates
PATCH /api/notifications/templates/{template_id}
DELETE /api/notifications/templates/{template_id}
"""

# Admins (or billing managers) only.
ADMIN = """
POST /api/admin/users
POST /api/admin/ownership/assign
PATCH /api/admin/users/{user_id}
POST /api/admin/users/{user_id}/password
DELETE /api/admin/users/{user_id}
POST /api/admin/groups
PATCH /api/admin/groups/{group_id}
DELETE /api/admin/groups/{group_id}
PUT /api/admin/groups/{group_id}/members
PUT /api/admin/groups/{group_id}/printer-access
POST /api/admin/users/{user_id}/2fa/reset
POST /api/admin/oidc-providers
PATCH /api/admin/oidc-providers/{provider_id}
DELETE /api/admin/oidc-providers/{provider_id}
POST /api/admin/blobs/leftovers/cleanup
DELETE /api/hardware/pack-kinds/{kind_id}
POST /api/admin/backups/run
POST /api/admin/backups/{run_id}/restore-settings
POST /api/admin/updates/check
POST /api/models/{slug}/orcaslicer
POST /api/models/{slug}/files/{file_id}/orcaslicer
POST /api/models/{slug}/files/{file_id}/orcaslicer/add
POST /api/orcaslicer/plugin/reinstall
DELETE /api/orcaslicer/session
POST /api/trash/purge-all
DELETE /api/archives/{archive_id}
POST /api/archives/purge/preview
POST /api/archives/purge/run
POST /api/archives/reprice
POST /api/color-catalog/reset
POST /api/tags/bulk-delete
POST /api/tags/bulk-merge
POST /api/tags/bulk-update
PATCH /api/tags/{tag_id}
DELETE /api/tags/{tag_id}
POST /api/tags/{tag_id}/merge
PATCH /api/categories/{category_id}
DELETE /api/categories/{category_id}
PUT /api/finance/config
POST /api/finance/cost-centers
PATCH /api/finance/cost-centers/{cost_center_id}
DELETE /api/finance/cost-centers/{cost_center_id}
POST /api/finance/deposits
DELETE /slicer/{path:path}
PATCH /slicer/{path:path}
POST /slicer/{path:path}
PUT /slicer/{path:path}
"""

# The caller's own account.
SELF = """
POST /api/auth/password
POST /api/auth/logout
POST /api/auth/2fa/totp/setup
POST /api/auth/2fa/totp/enable
POST /api/auth/2fa/totp/disable
POST /api/auth/2fa/backup/regenerate
POST /api/auth/2fa/email/request
POST /api/auth/2fa/email/enable
POST /api/auth/2fa/email/confirm
POST /api/auth/2fa/email/disable
POST /api/settings/api-tokens
DELETE /api/settings/api-tokens/{token_id}
POST /api/settings/api-keys
DELETE /api/settings/api-keys/{key_id}
POST /api/settings/api-keys/{key_id}/rotate
POST /api/settings/api-keys/{key_id}/extend
POST /api/oauth/requests/{request_id}/decision
DELETE /api/settings/connections/{connection_id}
PUT /api/user-notifications/preferences
"""

PUBLIC = """
POST /api/auth/login
POST /api/auth/2fa/verify
POST /api/auth/2fa/email/send
POST /api/archives/confirm/{token}/{verdict}
POST /oauth/token
POST /oauth/revoke
"""

# The extension's site-wide collection cache: a copy of remote lists, no owner.
TOKEN_CACHE = """
POST /api/ext/credentials/makerworld
POST /api/ext/collections
PUT /api/ext/collections/{list_id}
POST /api/ext/collections/{list_id}/items
"""

KINDS = ("OWNED", "SHARED_ADMIN", "ADD_ONLY", "USE", "REVIEW", "PRINTER")
KINDS += ("SETTINGS", "ADMIN", "SELF", "PUBLIC", "TOKEN_CACHE")


def entries(kind: str) -> list[tuple[str, str]]:
    return [tuple(line.split(" ", 1)) for line in globals()[kind].strip().splitlines()]


def declared() -> list[tuple[str, str]]:
    return [e for kind in KINDS for e in entries(kind)]


# ``USE`` / ``ADD_ONLY`` routes that are sent another item's id: why that's fine,
# or that it's refused. Each needs a case in ``test_foreign``.
_READS = "reads the items to print them out"
_COPY = "makes the caller's own copy"
_REFERS = "the new item only refers to it"
FOREIGN = {
    ("POST", "/api/hardware/export"): "the catalogue is shared; changes nothing",
    ("POST", "/api/ext/v2/library/hardware/export"): "the catalogue is shared; changes nothing",
    ("PUT", "/api/revisions/{revision_id}/guide/progress"): "the caller's own tick",
    ("DELETE", "/api/revisions/{revision_id}/guide/progress"): "clears the caller's own ticks",
    ("PUT", "/api/revisions/{revision_id}/guide/build"): "the caller's own build",
    ("POST", "/api/revisions/{revision_id}/guide/build/finish"): "finishes the caller's own build",
    ("POST", "/api/guide-builds/{build_id}/undo"): "another's build is not found",
    ("POST", "/api/files/{file_id}/slicer-link"): "a link that opens the file",
    ("POST", "/api/slicer-pipelines/{pipeline_id}/run"): "slicing into a model is owner-checked",
    ("POST", "/api/print/plan"): "works out a print, saves nothing",
    ("POST", "/api/print/send"): "printing others' files is allowed",
    ("POST", "/api/archives/{archive_id}/reprint"): "printing others' files is allowed",
    ("POST", "/api/spools/labels"): _READS,
    ("POST", "/api/spools/labels/preview"): _READS,
    ("POST", "/api/storage-locations/labels"): _READS,
    ("POST", "/api/files/{file_id}/recipe-from-settings"): _COPY,
    ("POST", "/api/profiles/{profile_id}/settings/save-as"): _COPY,
    ("POST", "/api/projects/from-template/{template_id}"): _COPY,
    ("POST", "/api/projects/{project_id}/create-template"): _COPY,
    ("POST", "/api/models/{model_id}/prints"): "adds the caller's own entry to the model's log",
    ("POST", "/api/notes"): "adds the caller's own note",
    ("POST", "/api/revisions/{revision_id}/guide/comments"): "adds the caller's own remark",
    ("POST", "/api/hardware/{hardware_id}/sources"): "adds a maker to the shared catalogue",
    ("POST", "/api/recipes"): _REFERS,
    ("POST", "/api/slicer-pipelines"): _REFERS,
    ("POST", "/api/projects"): _REFERS,
    ("POST", "/api/batches"): _REFERS,
    ("POST", "/api/queue"): "others' files may be queued; others' batches are refused",
    ("POST", "/api/queue/plates"): "others' files may be queued; others' batches are refused",
    ("POST", "/api/ext/v2/queue"): "others' files may be queued; others' batches are refused",
    ("POST", "/api/imports"): "takes no collection here",
    ("POST", "/api/ext/imports"): "others' collections are refused",
    ("POST", "/api/ext/v2/imports"): "others' collections are refused",
    ("POST", "/api/hardware/imports"): "another's saved mapping is not found",
    ("POST", "/api/ext/v2/library/hardware/imports"): "another's saved mapping is not found",
}
