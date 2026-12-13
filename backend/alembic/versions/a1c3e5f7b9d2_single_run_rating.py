"""one rating per run: carry prints.quality labels into archive verdicts

Revision ID: a1c3e5f7b9d2
Revises: e7f9a1b3c5d8
"""

from alembic import op

revision = "a1c3e5f7b9d2"
down_revision = "e7f9a1b3c5d8"
branch_labels = None
depends_on = None

# A verdict nobody chose: the plate-clear prompt, or the API with no user behind it.
_AUTOMATIC = (
    "(a.user_verdict_source = 'plate_clear' OR "
    "(a.user_verdict_source = 'api' AND a.verdict_by_user_id IS NULL))"
)
_NEW = "CASE p.quality WHEN 'good' THEN 'good' ELSE 'bad' END"


def upgrade() -> None:
    # A user's label on the current run becomes the archive's verdict when the
    # archive has none or only an automatic one (explicit verdicts win). A bad
    # label fails the result exactly as a bad verdict does; flipping an
    # automatic bad to good removes the failure it set.
    op.execute(
        f"""
        WITH changed AS (
            UPDATE print_archives a
            SET user_verdict = {_NEW},
                user_verdict_source = 'card',
                verdict_at = now(),
                verdict_by_user_id = NULL,
                confirm_requested = false,
                confirm_token_used_at = CASE
                    WHEN a.confirm_token IS NOT NULL AND a.confirm_token_used_at IS NULL
                    THEN now() ELSE a.confirm_token_used_at END,
                result_override = CASE
                    WHEN p.quality = 'reject' THEN
                        CASE WHEN a.result = 'failed' THEN NULL ELSE 'failed' END
                    WHEN a.user_verdict = 'bad' AND a.result_override = 'failed' THEN NULL
                    ELSE a.result_override
                END
            FROM prints p
            WHERE p.print_job_id = a.print_job_id
              AND p.quality IS NOT NULL
              AND (a.user_verdict IS NULL
                   OR ({_AUTOMATIC} AND a.user_verdict IS DISTINCT FROM {_NEW}))
            RETURNING a.print_job_id, a.user_verdict, a.result, a.result_override
        )
        UPDATE prints p
        SET result = CASE
            WHEN c.user_verdict = 'bad' THEN 'fail'
            WHEN COALESCE(c.result_override, c.result) = 'completed' THEN 'success'
            ELSE p.result END
        FROM changed c
        WHERE p.print_job_id = c.print_job_id
        """
    )
    # Every other verdict wins over its run's label.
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
    # A good run keeps no failure reason.
    op.execute(
        "UPDATE prints SET failure_reason = NULL "
        "WHERE quality = 'good' AND failure_reason IS NOT NULL"
    )
    # Rejected older archived runs (not any archive's current run) count as failed.
    op.execute(
        """
        UPDATE prints p SET result = 'fail'
        WHERE p.quality = 'reject' AND p.result <> 'fail' AND p.archive_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM print_archives a3 WHERE a3.print_job_id = p.print_job_id)
        """
    )


def downgrade() -> None:
    pass
