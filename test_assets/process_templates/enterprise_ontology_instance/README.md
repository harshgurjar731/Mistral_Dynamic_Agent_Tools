# Process template: Enterprise ontology instance (v1.1)

`enterprise_ontology_instance_v1_1.schema.json` is a process template (a JSON Schema, draft 2020-12) for
"Enterprise ontology instance" documents: industry-pack slices such as
`o2c_deliver_outbound_v0_1.json` (Order to Cash: Deliver and Outbound Logistics).

## Use it

1. **Raise the document size limit.** Settings → Process knowledge → *Max process document size*
   (`PROCESS_DOC_MAX_KB`, default 512 KB, maximum 10240 KB). The O2C slice is 5,536 KB, so set the limit to
   at least 6144. With the default, the document fails the file pass (`too_large`) before the schema is
   checked.
2. **Upload the template.** Settings → Process templates → Upload, at the scope where these documents are
   filed (for example the Industrial manufacturing industry, or the Order to Cash process). The app detects
   it as a schema (it has `$schema`), not as an example.
3. **Upload the document** under that scope on the Processes page.

## What it checks

- Top level: `_template_info` (`template_name` must be "Enterprise ontology instance", `template_version`
  any 1.x), `manifest`, `entities` with all eight packages A–H, and `relationships`.
- Every entity: the shared envelope (`entity_type` fixed per bucket, `slug`, `uri` = `onto:<entityType>/<slug>`,
  `name`, `description`, `attributes`, `meta`), plus that type's own required attributes. For example,
  a KPI needs `kpi_scope`, `kpi_category`, `formula`, `unit` and `direction`, and a Process needs
  `process_level`, `level_label` and `meta.view`.
- Every relationship: id `rel_NNNNN`, a source and a target, metadata, optional qualifiers. The 39 known
  relationship types must carry their metamodel id (`child_of` → `R19`, …). New types are allowed if they
  are snake_case with an id like `R101`.
- Closed vocabularies are enforced: confidence, assertion, view, severity, control type, key role, data
  classification, RACI and evidence type. Open vocabularies only carry `examples`.
- The 25 buckets that this slice leaves empty (`policies`, `locations`, …) accept any well-formed entity.

JSON Schema cannot check across records, so these are not checked: that `source`/`target` and evidence
ids point at real entities, that slugs are unique, and that `manifest.contents.entity_counts` matches the
data. In `o2c_deliver_outbound_v0_1.json` all references resolve and ids are unique. `entity_counts` leaves
out `Evidence` (247 entities).

## Example sub-process

`RECEIVE_VERIFY_EXAMPLE.md` covers one sub-process slice for this template, *Receive and verify product by
customer* (SCOR sD1.13). It has three parts: a fill-in template (`receive_verify_by_customer.blank.json`),
the filled document (`../../process_documents/o2c_receive_verify_by_customer_v0_1.json`, 483 KB, within the
default size limit) and a workflow prompt with run inputs for the O2C demo database. Rebuild both JSON files
with `python build_receive_verify_example.py`.

## Rebuild

```
python build_template.py
```

The schema is generated, so edit `build_template.py` rather than the JSON. It is fully inlined (no
`$ref`) because the app's "blank" download, `skeleton_from_schema`, does not resolve references.
