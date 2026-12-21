-- Daily totals per event (src/index.ts count()). Nothing about the person.
--   login_start       detail: free | premium | unknown (which addon asked)
--   login_ok          detail: free | premium | unknown
--   login_not_patron  detail: free | premium | unknown
--   login_error       detail: state | declined | config | patreon
--   download          detail: the version downloaded
CREATE TABLE counts (
  day TEXT NOT NULL,
  event TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  n INTEGER NOT NULL,
  PRIMARY KEY (day, event, detail)
);
