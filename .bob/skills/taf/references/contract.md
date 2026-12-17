# Delivery contract

In these examples `RUN` means `python3 .bob/skills/taf/scripts/taf.pyz deliver`. Use the equivalent source command from SKILL.md when working in the TAF Core repository.

```sh
RUN --json -- 'OUTCOME'
RUN --find 'access owner review' --json -- 'OUTCOME'
RUN --source 'intake.csv' --line 2 --json -- 'OUTCOME'
RUN --plan .taf-work/JOB/plan.json --json -- 'OUTCOME'
RUN --check --json -- 'OUTCOME'
```

Replace JOB with the directory from the returned `context` path. Put the plan beside context.json. The agent writes this JSON. The user only supplies the outcome. Inspect `context.json` selectively or use `--full` for small projects. It contains the selected source index, graph, conflicts, obligations, current tasks, plan and record summaries. A compact fact lists subject, relation, object, source, line and extraction method. Excerpts are partial. Use file search and numbered source lookups when the summary is insufficient.

For text, use a one-based physical line. For CSV use the starting physical line of the record, for JSON the record number, for Word the paragraph number, and for Excel the workbook-wide nonempty row number. For unsupported files retain a reviewed source reference and evidence with the output. Never copy secrets into plans or receipts.

## Example plan for a document request

```json
{
  "revision": 0,
  "tasks": [
    {
      "id": "guide",
      "action": "Produce a starter guide with the owner and first required step",
      "acceptance": "The guide names Mina and explains how to request Atlas access",
      "sources": [{"path":"intake.csv","line":2}],
      "checks": [{"path":"handoff/Guide.md","contains":["Mina","Request Atlas access"]}]
    }
  ]
}
```

Use the **current top-level revision** each time you submit the entire plan. It advances after saving. Use project-relative paths. A task can also have `"needs":["guide"]` for earlier tasks, `"records":["REQ-001"]` for selected TAF records, or `"blocker":"Only the account owner can approve the pending invitation"`. Only blocked tasks may omit checks. Removing a blocker requires evidence and a revised plan. Include specific checks for every requirement and the final artifact. Verify document substance or code behavior yourself. Text checks only test exact UTF-8 fragments.

For a manually reviewed binary, test report or sanitized external receipt use a check like `{"path":"results/report.pdf","sha256":"<64 lowercase hex characters>","observation":"Inspected both rendered pages. The dates and owners match the signed brief."}`. Read the artifact before computing its SHA-256. Use a real observation. Preserve independent test results when available. A reported review proves only that the same bytes are present.

## Source interpretation and conflicts

Add optional top-level `claims` to capture domain-specific links the parser missed. Each must cite a real excerpt. For example `{"subject":"North","subject_type":"project","relation":"uses","object":"Atlas","object_type":"system","path":"intake.csv","line":2}`. Use snake_case for types and relations. Use `owned_by`, `due_on`, `has_status`, `requires`, `follows_rule`, `blocked_by`, `accepted_when` where appropriate. A claim records an interpretation, never proof or permission.

Connect each applicable obligation to a task by including its source path and line. Inspect every competing owner, status or deadline. For a resolved conflict or genuinely out-of-scope observation add a top-level `resolutions` list with entries like `{"conflict":"<exact current ID>","reason":"The signed intake at intake.csv row 2 supersedes the draft at notes.md line 7."}`. Read full conflict sources in `graph.conflicts`. Never invent a rationale. Preserve unresolved items, execute independent actions and seek a decision only when necessary. When new claims introduce conflicts, refresh first to get their IDs.

If several obligations share a line, also put their individual IDs in the relevant task's `covers` array. Review the `unassigned` list after saving. Inspect `related_proposals` for past interpretations of unchanged materials. Adopt only those you verify by citing the source again in your own claims.

`--check` returns exit 1 when work remains. `checks_passed` verifies declared local checks only. Pin sources before editing them. A changed input invalidates the relevant task. Check `changed_requirement_sources` and `changed_outputs` even if all individual text checks pass. Inspect the new content, rerun affected tests and include the changed paths or record IDs in the top-level `reviewed` array for that one save. Remove obsolete resolution IDs and reassess the alternatives. If a previous run already succeeded, recheck it without repeating external actions. A missing or failed check is never evidence of a completed outcome.
