# Overleaf Review Task

## Files

- Staged LaTeX file: `<STAGED_FILE_PATH>`
- Suggestions JSON output: `<SUGGESTIONS_FILE_PATH>`
- Prompt backup text file: `<PROMPT_FILE_PATH>`

## First Steps

1. Before doing the review, save this entire prompt text verbatim to `<PROMPT_FILE_PATH>`.
2. If your context is compacted later, reopen that text file and continue from it.
3. Review the staged file in quick mode.
4. Create or overwrite the suggestions JSON file.

## Execution Mode

### Quick Mode

- Review the document yourself in a single pass.
- Write one consolidated JSON file.
- Do not launch agent teams, parallel subtasks, or chunk-level workers for this run.

## Quality Bar

- Be comprehensive, but stay selective.
- Sweep the entire document from top to bottom.
- Include all worthwhile, non-overlapping suggestions.
- Do not pad the output with low-value or debatable rewrites.
- Prefer fewer, higher-confidence suggestions over many marginal ones.

## Output Schema

Write a JSON array to the suggestions output file. Use this object format for every suggestion:

```json
{
  "original_text": "exact text from the staged file",
  "replacement_text": "proposed replacement text",
  "rationale": "one concise reason",
  "category": "grammar | style | content"
}
```

## Hard Requirements

- Keep suggestions in the order they appear in the document.
- The `original_text` must match the file exactly.
- Do not write markdown or code fences into the JSON output file.
- Do not edit the staged LaTeX file itself.
- Do not edit LaTeX commands, bibliography commands, labels, cross-references, environments, or equations unless explicitly requested.
- Focus on prose improvements around the LaTeX rather than LaTeX syntax changes.
- Use `content` only for substantive argument, logic, evidence, or meaning issues.
- Use `style` only for material clarity or flow improvements, not for subjective rewrites.
- Do not emit overlapping suggestions.
- If no changes are needed, write `[]`.

## Final Response

- After writing the files, reply with one short confirmation sentence only.
