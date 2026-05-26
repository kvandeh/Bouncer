# Prompts

Each `.md` file is a single LLM system prompt the app uses at runtime. Files are loaded by `api.modules.prompts.load(name)` which strips Markdown headers / metadata frontmatter and returns just the prompt body.

## Conventions

- **Active prompts** — `expand_instruction.md`, `track_blurb.md`
- **Legacy / deprecated** — files prefixed `legacy_` are not loaded by code but kept for reference
- Each file should document: which function uses it, the model + token limits, when it's called, and ideally include input/output examples
