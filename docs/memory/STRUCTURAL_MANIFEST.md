# Validate curated structural knowledge

An operator can validate a reviewed structural memory manifest before enabling
any runtime consumer. Place the JSON file at
`<ROBOTHOR_WORKSPACE>/brain/workflows/.structural-manifest.json`, with source
citations under the configured workspace's `repos/<repository>/` tree, then run:

```bash
python -m scripts.validate_structural_memory
```

The command reads only the fixed operator workspace and prints record counts
and stale record IDs. It exits nonzero when the manifest is missing, malformed,
or cites stale sources. It does not publish claims to agent recall, write memory
records, execute procedures, call a model, or send source content to a service.
The operator reviews whether each summary follows from its cited files; a hash
proves which bytes were checked, not the summary's truth.

Each record needs a tenant, explicit scope, observation timestamp, bounded
summary and one or two SHA-256 source citations. A synthetic example is:

```json
{
  "schema_version": 1,
  "records": [
    {
      "id": "example-queue-owner-v1",
      "tenant_id": "example-tenant",
      "kind": "invariant",
      "scope": "agent:example-agent",
      "subject": "synthetic-queue",
      "summary": "The example service owns the synthetic queue.",
      "observed_at": "2026-01-01T00:00:00+00:00",
      "sources": [
        {
          "path": "repos/example/src/service.txt",
          "sha256": "<SHA-256 of the reviewed file bytes>"
        }
      ]
    }
  ]
}
```

Record IDs must be unique. Several records may share a tenant, kind and
subject; each keeps its own declared version, scope and citations. A source
whose bytes return to the cited hash becomes current again on the next audit.

The validator refuses absolute paths, traversal, symlinks, nonregular files
such as named pipes, hidden and known secret paths, and citations outside
`repos/`. It reads at most 256 KiB per
source file and 1 MiB for the manifest, with at most 64 records. An expired,
changed or missing citation marks its record stale. Output never includes
summaries or source bytes. Record IDs must be opaque identifiers without spaces
or free text because stale IDs appear in the command output.

The configured workspace may itself use a filesystem symlink or have a
symlinked ancestor. The validator resolves that workspace once, then refuses
symlinks in manifest and source paths beneath it. A manifest deleted or made
malformed during an audit makes the command fail rather than report zero
records as a clean result. Agent reads revoke their cached view on that edit.

This release adds the **validation tool only**. Scoped agent retrieval and
automatic ingestion require separate authorization and release review.
