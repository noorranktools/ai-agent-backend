-- Run this once on Neon to create all tables.
-- Neon dashboard → SQL Editor → paste and run.

CREATE TABLE IF NOT EXISTS machines (
    machine_id        TEXT PRIMARY KEY,
    last_seen         TIMESTAMPTZ,
    connector_status  TEXT,
    agent_version     TEXT,
    agent_status      TEXT,
    last_valid_state  TEXT,
    agent_py_pending  BOOLEAN DEFAULT FALSE,
    source_ip         TEXT,
    is_duplicate      BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS licenses (
    machine_id  TEXT PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'allowed'
);

CREATE TABLE IF NOT EXISTS agent_versions (
    version     TEXT PRIMARY KEY,
    url         TEXT NOT NULL,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS dicom_studies (
    id              SERIAL PRIMARY KEY,
    machine_id      TEXT NOT NULL,
    study_uid       TEXT NOT NULL,
    phase           TEXT NOT NULL,
    r2_key          TEXT NOT NULL,
    file_size_bytes BIGINT,
    modality        TEXT,
    captured_at     TIMESTAMPTZ DEFAULT NOW()
);
