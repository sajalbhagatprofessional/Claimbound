# Schema upgrades

The base schema is `../schema.sql`, at version 1.

Add a new upgrade as a numbered SQL file here, for example `0002_add_source_note.sql`.
The store applies files in number order when it opens an older database. Each file and the
new `PRAGMA user_version` commit together, so a failed upgrade leaves the old version intact.
