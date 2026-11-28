CREATE TABLE members (
    id VARCHAR(32) PRIMARY KEY,
    handle VARCHAR(40) UNIQUE NOT NULL,
    secret VARCHAR(220) NOT NULL
);
CREATE TABLE sessions (
    digest VARCHAR(64) PRIMARY KEY,
    member_id VARCHAR(32) NOT NULL REFERENCES members(id),
    expires_at BIGINT NOT NULL
);
CREATE TABLE workshops (
    id VARCHAR(32) PRIMARY KEY,
    host_id VARCHAR(32) NOT NULL REFERENCES members(id),
    title VARCHAR(90) NOT NULL,
    starts_at BIGINT NOT NULL,
    capacity INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 60),
    booked INTEGER NOT NULL DEFAULT 0 CHECK (booked BETWEEN 0 AND capacity)
);
CREATE TABLE bookings (
    id VARCHAR(32) PRIMARY KEY,
    member_id VARCHAR(32) NOT NULL REFERENCES members(id),
    workshop_id VARCHAR(32) NOT NULL REFERENCES workshops(id),
    UNIQUE (member_id, workshop_id)
);
CREATE TABLE outbox (
    id VARCHAR(32) PRIMARY KEY,
    member_id VARCHAR(32) NOT NULL REFERENCES members(id),
    message VARCHAR(180) NOT NULL,
    retry_after BIGINT NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1))
);
CREATE TABLE notifications (
    event_id VARCHAR(32) PRIMARY KEY REFERENCES outbox(id),
    member_id VARCHAR(32) NOT NULL REFERENCES members(id),
    message VARCHAR(180) NOT NULL
);
CREATE TABLE catalog_version (id INTEGER PRIMARY KEY CHECK (id = 1), revision BIGINT NOT NULL);
INSERT INTO catalog_version (id, revision) VALUES (1, 0);
