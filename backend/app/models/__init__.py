"""SQLAlchemy ORM models for tdmm.

Importing this package registers every mapped class on the shared
``Base.metadata`` so Alembic autogeneration and ``Base.metadata.create_all``
see the full schema (SPEC "Data model").
"""

from app.models.assemblies import DesignSource, RevisionAssembly
from app.models.audit_log import AuditLog
from app.models.auth import (
    ApiToken,
    AuthEphemeralToken,
    Group,
    GroupMember,
    OidcProvider,
    PrinterAccess,
    Session,
    User,
    UserOtpCode,
    UserTotp,
)
from app.models.base import Base
from app.models.billing import CostCenter, LedgerEntry
from app.models.collections import (
    AutofollowDismissed,
    FollowedCollection,
    PendingImport,
    RemoteCollectionCache,
    RemoteCollectionItem,
)
from app.models.detection import FailureDetection
from app.models.drying import ScheduledDrying
from app.models.external_link import ExternalLink
from app.models.guides import (
    GuideBuild,
    GuideComment,
    GuideProgress,
    GuideStep,
    GuideUse,
    HardwareFile,
    HardwareItem,
    HardwareSource,
    HardwareStock,
    RevisionGuide,
)
from app.models.hardware_import import (
    HardwareImport,
    HardwareImportRow,
    HardwareKindDef,
    HardwareMapping,
    HardwarePack,
    HardwarePackEntry,
    HardwarePackFile,
)
from app.models.home_assistant import HaLink
from app.models.inventory import (
    ColorCatalogEntry,
    LocationHaSensor,
    Spool,
    SpoolmanPush,
    SpoolmanSyncState,
    SpoolSlot,
    SpoolSupplier,
    SpoolUsage,
    StockSkuSettings,
    StorageLocation,
    Supplier,
)
from app.models.kprofiles import KProfileNote, SpoolKProfile
from app.models.library import (
    Blob,
    Category,
    File,
    FilePart,
    Model,
    Note,
    Print,
    PrintBatch,
    PrintQueueEntry,
    Revision,
    Tag,
    model_tags,
)
from app.models.notify import (
    NotificationChannel,
    NotificationLog,
    NotificationTemplate,
    UserEmailPreference,
)
from app.models.oauth import OAuthGrant, OAuthToken
from app.models.ops import BackupRun, MaintenanceLog, MaintenanceTask, SmartPlug
from app.models.overlay_token import OverlayToken
from app.models.printing import AmsLabel, PlateReference, PrintArchive, Printer, PrintJob
from app.models.processing import AssemblyThumb, BlobMeta, BlobParts, Derivative, PartHoles
from app.models.projects import Project, ProjectAttachment, ProjectEvent, ProjectItem
from app.models.sensors import PrinterSensorSample
from app.models.slicing import PrintRecipe, SliceJob, SlicerPipeline, SlicerProfile, SlicerVersion
from app.models.storage import FileLocation, PendingStorageDelete, StorageBackendRow
from app.models.system import Import, Job, ScanRun, Setting
from app.models.tag_links import (  # noqa: F401
    followed_collection_tags,
    model_file_tags,
    print_archive_tags,
    project_attachment_tags,
    project_tags,
)
from app.models.virtual_printer import VirtualPrinter

__all__ = [
    "BackupRun",
    "MaintenanceLog",
    "MaintenanceTask",
    "SmartPlug",
    "ApiToken",
    "AuditLog",
    "AssemblyThumb",
    "Base",
    "Blob",
    "BlobMeta",
    "BlobParts",
    "PartHoles",
    "Category",
    "CostCenter",
    "Derivative",
    "DesignSource",
    "ExternalLink",
    "OverlayToken",
    "File",
    "FilePart",
    "FileLocation",
    "PendingStorageDelete",
    "FollowedCollection",
    "Group",
    "GroupMember",
    "HaLink",
    "HardwareFile",
    "HardwareImport",
    "HardwareImportRow",
    "HardwareItem",
    "HardwareKindDef",
    "HardwareMapping",
    "HardwarePack",
    "HardwarePackEntry",
    "HardwarePackFile",
    "HardwareSource",
    "HardwareStock",
    "VirtualPrinter",
    "Import",
    "Job",
    "LedgerEntry",
    "Model",
    "Note",
    "NotificationChannel",
    "NotificationLog",
    "NotificationTemplate",
    "AuthEphemeralToken",
    "OAuthGrant",
    "OAuthToken",
    "OidcProvider",
    "UserOtpCode",
    "UserEmailPreference",
    "UserTotp",
    "AutofollowDismissed",
    "PendingImport",
    "Print",
    "AmsLabel",
    "PlateReference",
    "ScheduledDrying",
    "KProfileNote",
    "SpoolKProfile",
    "Printer",
    "PrinterAccess",
    "FailureDetection",
    "PrinterSensorSample",
    "PrintArchive",
    "PrintBatch",
    "Project",
    "ProjectAttachment",
    "ProjectEvent",
    "ProjectItem",
    "PrintJob",
    "PrintQueueEntry",
    "PrintRecipe",
    "RemoteCollectionCache",
    "RemoteCollectionItem",
    "Revision",
    "RevisionAssembly",
    "RevisionGuide",
    "GuideProgress",
    "GuideStep",
    "GuideBuild",
    "GuideComment",
    "GuideUse",
    "ScanRun",
    "Session",
    "Setting",
    "SliceJob",
    "SlicerPipeline",
    "SlicerProfile",
    "SlicerVersion",
    "ColorCatalogEntry",
    "LocationHaSensor",
    "Spool",
    "SpoolSupplier",
    "StorageLocation",
    "Supplier",
    "SpoolSlot",
    "SpoolmanPush",
    "SpoolmanSyncState",
    "SpoolUsage",
    "StockSkuSettings",
    "StorageBackendRow",
    "Tag",
    "User",
    "model_tags",
]
