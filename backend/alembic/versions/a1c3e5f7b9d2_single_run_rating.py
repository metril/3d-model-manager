"""one rating per run: carry prints.quality labels into archive verdicts

Revision ID: a1c3e5f7b9d2
Revises: e7f9a1b3c5d8
"""

from alembic import op

revision = "a1c3e5f7b9d2"
down_revision = "e7f9a1b3c5d8"
branch_labels = None
depends_on = None

_ARCHIVED = (
    "(p.archive_id IS NOT NULL OR EXISTS ("
    "SELECT 1 FROM print_archives a2 WHERE a2.print_job_id = p.print_job_id))"
)


def upgrade() -> None:
    # An existing verdict wins: the current run's label follows it.
    op.execute(
        """
        UPDATE prints p
        SET quality = CASE a.user_verdict WHEN 'good' THEN 'good' ELSE 'reject' END
        FROM print_archives a
        WHERE a.print_job_id = p.print_job_id
          AND a.user_verdict IS NOT NULL
          AND p.quality IS DISTINCT FROM
              CASE a.user_verdict WHEN 'good' THEN 'good' ELSE 'reject' END
        """
    )
    # A label on a run without a verdict becomes the archive's verdict; a
    # reject fails the result exactly as a bad verdict does.
    op.execute(
        """
        UPDATE print_archives a
        SET user_verdict = CASE p.quality WHEN 'good' THEN 'good' ELSE 'bad' END,
            user_verdict_source = 'card',
            verdict_at = now(),
            confirm_requested = false,
            result_override = CASE
                WHEN p.quality <> 'reject' THEN a.result_override
                WHEN a.result = 'failed' THEN NULL
                ELSE 'failed'
            END
        FROM prints p
        WHERE p.print_job_id = a.print_job_id
          AND a.user_verdict IS NULL
          AND p.quality IS NOT NULL
        """
    )
    # Rejected archived runs (current or older) count as failed prints.
    op.execute(
        f"""
        UPDATE prints p SET result = 'fail'
        WHERE p.quality = 'reject' AND p.result <> 'fail' AND {_ARCHIVED}
        """
    )


def downgrade() -> None:
    pass
