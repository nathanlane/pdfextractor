# Guide readers to a first verified Markdown file

## Context

The README combined installation, reference material and recovery procedures.
A reader had to work through provider choices and advanced options before they
could tell where one local extraction would save its result.

## Decision

Adopt the [GitHub documentation guide for CLI and agent projects](../documentation.md).
Both Quickstarts use the same synthetic digital PDF and end with the same
observable result. The reader opens the adjacent Markdown and checks its text
and physical page marker. This first task needs no key or paid upload.

Keep the [README](../../README.md) focused on orientation, shared installation
and the first result. Put longer procedures in the [usage guide](../usage.md)
and link directly to them from the README and agent instructions. Keep the old
agent setup anchor because installed skill copies already link to it. Use a
short inline GIF for the opening demonstration and keep the commands and
prompts usable without media. Follow [ADR-0001](0001-agent-first-pdf-extraction.md)
for the shared runtime design.

## Maintenance

Keep the checker small, offline and limited to the supported Markdown
structure and links. Review visual clarity and accuracy separately. Include
public documentation and its assets in the committed release allowlist and
check links against the exported tree before publication.
