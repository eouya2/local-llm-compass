"""Renewal of a claimed lease no longer depends on plan/consent expiry.

Consent expiry gates admission (job creation and claim). A job claimed under a valid consent keeps a
renewable lease while it downloads and runs, even past the plan/consent `expires_at`; revocation still
ends it through the cancel path (revoke requests the stop) or by the consent no longer being active,
and runner revocation still releases the lease.
"""

revision = "0006_lease_outlives_consent"
down_revision = "0005_job_dispatch"
branch_labels = None
depends_on = None


def _0005():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).with_name("0005_job_dispatch.py")
    spec = importlib.util.spec_from_file_location("job_dispatch_0005", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upgrade():
    dispatch = _0005()
    # UPDATE (renewal): a stop request, or a still-active consent (no expiry check). INSERT: full admission.
    dispatch.guard_lease("((TG_OP = 'UPDATE' AND (j.cancel_requested OR c.status = 'active')) OR ("
                         + dispatch.ADMISSION + "))")


def downgrade():
    dispatch = _0005()
    dispatch.guard_lease("((TG_OP = 'UPDATE' AND j.cancel_requested) OR (" + dispatch.ADMISSION + "))")
