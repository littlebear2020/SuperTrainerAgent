"""ORM model registration entry point.

Importing this module ensures all ORM models are registered with
``Base.metadata`` so Alembic autogenerate detects every table.

The actual ORM classes have moved to entity-specific subpackages:
- ``deerflow.persistence.thread_meta``
- ``deerflow.persistence.run``
- ``deerflow.persistence.feedback``
- ``deerflow.persistence.user``
- ``deerflow.persistence.invite``
- ``deerflow.persistence.model_pricing``

``RunEventRow`` remains in ``deerflow.persistence.models.run_event`` because
its storage implementation lives in ``deerflow.runtime.events.store.db`` and
there is no matching entity directory.
"""

from deerflow.persistence.feedback.model import FeedbackRow
from deerflow.persistence.invite.model import InviteConfigRow
from deerflow.persistence.media_pricing.model import MediaPricingRow
from deerflow.persistence.model_channel.model import (
    CapabilityBindingRow,
    ModelChannelCredentialRow,
    ModelChannelRow,
    ModelConfigAuditRow,
    ModelRegistryBaselineRow,
    ModelRegistryMetaRow,
)
from deerflow.persistence.model_pricing.model import ModelPricingRow
from deerflow.persistence.models.run_event import RunEventRow
from deerflow.persistence.run.model import RunRow
from deerflow.persistence.thread_meta.model import ThreadMetaRow
from deerflow.persistence.user.model import UserRow

__all__ = [
    "CapabilityBindingRow",
    "FeedbackRow",
    "InviteConfigRow",
    "MediaPricingRow",
    "ModelChannelCredentialRow",
    "ModelChannelRow",
    "ModelConfigAuditRow",
    "ModelPricingRow",
    "ModelRegistryBaselineRow",
    "ModelRegistryMetaRow",
    "RunEventRow",
    "RunRow",
    "ThreadMetaRow",
    "UserRow",
]
