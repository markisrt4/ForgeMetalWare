# Documentation maintenance

Every release must keep current developer instructions separate from historical release notes.

- README is the entry point, not a cumulative change history.
- Current commands, defaults and configuration belong in living guides.
- CHANGELOG summarizes version changes; docs/releases records release-specific changes, migration, limitations and verified qualification.
- Link to the authoritative guide instead of duplicating instructions.
- Check examples against the actual CLI and policy parsers. State prerequisites, side effects, caching and authorization when relevant.
- Preserve historical evidence and repair links when moving content.
- Run documentation validation and whitespace checks before acceptance.

Do not mark a release qualified until evidence exists. Automatic reference generation is deferred to the configuration architecture workstream.
