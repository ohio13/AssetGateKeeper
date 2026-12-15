-- 0004 verdict warnings: the notes the gate makes without failing a file.
--
-- The gate has sent "warnings" with every verdict since the pixel checks (a
-- normal map whose green points the wrong way, a packed mask never packed, an
-- animated GIF), but the server kept only the problems, so a file that passed
-- with a note never reached the dashboard (15 Dec 2026).
CREATE TABLE IF NOT EXISTS warnings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    verdict_id INTEGER NOT NULL REFERENCES verdicts(id) ON DELETE CASCADE,
    message    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_warnings_verdict ON warnings(verdict_id);
