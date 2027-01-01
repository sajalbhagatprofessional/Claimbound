-- BeHive 0.9.0 reads these counters, but its own setup doesn't create them on PostgreSQL.
-- Without them it can't save any page it reads, and every question fails.
CREATE SEQUENCE IF NOT EXISTS hive_citations_seq;
CREATE SEQUENCE IF NOT EXISTS hive_clusters_seq;
CREATE SEQUENCE IF NOT EXISTS hive_content_seq;
CREATE SEQUENCE IF NOT EXISTS hive_entities_seq;
CREATE SEQUENCE IF NOT EXISTS hive_facts_seq;
CREATE SEQUENCE IF NOT EXISTS hive_gaps_seq;
CREATE SEQUENCE IF NOT EXISTS hive_prescout_seq;
CREATE SEQUENCE IF NOT EXISTS hive_sources_id_seq;
CREATE SEQUENCE IF NOT EXISTS hive_sources_seq;
CREATE SEQUENCE IF NOT EXISTS hive_triples_seq;
