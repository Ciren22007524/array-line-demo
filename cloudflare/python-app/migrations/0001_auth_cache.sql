CREATE TABLE IF NOT EXISTS auth_cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_cache_expiry ON auth_cache(expires);
