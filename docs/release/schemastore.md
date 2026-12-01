# SchemaStore: publish the versioned misata.yaml schema

SchemaStore already lists `misata.yaml`. Editors fetch the schema from the
entry's `url`, which serves the newest version of the format and does not
change. This update adds a `versions` map so a tool can ask for version 1 by
number.

Submit it once `spec/v1/misata.schema.json` is on `main`, so the new URL
resolves:

```bash
curl -fsS https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/v1/misata.schema.json \
  | python -c "import json, sys; print(json.load(sys.stdin)['\$id'])"
```

## The change

In `src/api/json/catalog.json` of
[SchemaStore/schemastore](https://github.com/SchemaStore/schemastore), replace
the existing entry:

```json
    {
      "name": "misata.yaml",
      "description": "Misata synthetic-data declaration: tables, relationships, exact aggregate curves, and identities for the misata generator",
      "fileMatch": [
        "misata.yaml",
        "misata.yml",
        "*.misata.yaml",
        "*.misata.yml"
      ],
      "url": "https://raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.schema.json"
    },
```

with:

```json
    {
      "name": "misata.yaml",
      "description": "Misata synthetic-data declaration: tables, relationships, exact aggregate curves, and identities for the misata generator",
      "fileMatch": [
        "misata.yaml",
        "misata.yml",
        "*.misata.yaml",
        "*.misata.yml"
      ],
      "url": "https://raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.schema.json",
      "versions": {
        "1": "https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/v1/misata.schema.json"
      }
    },
```

`name`, `description`, `fileMatch` and `url` are unchanged. Run SchemaStore's
`npm run check` (or let its CI run) before opening the pull request.

## Pull request

**Title:** `Add versions to the misata.yaml catalog entry`

**Body:**

```markdown
Adds a `versions` map to the existing `misata.yaml` entry.

- `url` and `fileMatch` are unchanged, so every editor that resolves the
  schema today keeps resolving the same document.
- `"1"` points at the published copy of version 1 of the format,
  `spec/v1/misata.schema.json`, whose `$id` is that URL. Documents declare
  their version with an optional top-level `spec_version: 1`.
- The format's versioning rules are in the specification:
  https://github.com/rasinmuhammed/misata/blob/main/spec/README.md#versioning
```
