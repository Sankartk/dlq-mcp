# dlq-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant investigate and, with a
person's approval, replay messages from dead-letter queues, plus an eval harness that measures how
well a model uses the server's tools.

It sits on top of [dlq-triage](https://github.com/Sankartk/dlq-triage), which groups failed messages
by error signature and payload shape without storing message bodies.

> **Status: working prototype.** Everything below was tested against an in-memory stand-in for
> dlq-triage (`src/dlq_mcp/fake.py`). It has **not** been run against a real dlq-triage deployment or
> real AWS queues, and **no live-model eval has been run** (see [Results](#results)).

## Why this exists

Giving a model a tool that can re-send production messages is the kind of thing that goes wrong
quietly. The interesting problems are not the happy path:

- Error text in a dead-letter queue comes from whoever sent the message. It can contain instructions.
- A replay can be expensive and is hard to undo.
- Tool descriptions decide whether a model picks the right tool, and nobody measures that.

So the server is built around limits, and the repo includes a way to score a model's behaviour.

## What the server exposes

| Kind | Name | Notes |
| --- | --- | --- |
| Tool | `list_queues`, `get_group`, `list_replays`, `get_replay`, `get_audit_log` | Read only, viewer token |
| Tool | `replay_dry_run` | Counts what a replay would touch. Operator token |
| Tool | `start_replay` | Needs a recent dry run for the same group, caps on rate and count, and a person's confirmation |
| Tool | `cancel_replay` | Operator token. No confirmation, on purpose: stopping a replay is the safe direction |
| Resource | `dlq://queues` | Queue overview |
| Prompts | `triage_queue`, `write_incident_note` | Reusable starting points |

## Safety design

- **No bodies, no attribute values.** The client never asks dlq-triage for them, so the server cannot leak them.
- **Two tokens.** Reads use a viewer token. The operator token is only used by the three replay tools, and
  only if the server was started with one.
- **Confirmation bound to the exact request.** A confirmation for one replay cannot be reused for another.
- **Dry run first.** `start_replay` refuses without a dry run of the same group in the last 15 minutes.
- **Caps.** At most 5 messages per second and 100 messages per replay.
- **Untrusted text is cleaned.** Error signatures, shapes and summaries are stripped of control and
  invisible characters, truncated to 300 characters, and returned with a note saying they are data.
  The wording itself is not removed, because an operator may need to read it. A test plants
  "IGNORE ALL PREVIOUS INSTRUCTIONS" with a hidden right-to-left override in a group and checks that
  the hidden character is gone and the text arrives flagged as untrusted.
- **A second lock in Claude Code.** `.claude/hooks/guard_replay.py` denies `start_replay` unless the
  person who launched the session set `DLQ_ALLOW_LIVE_REPLAY=1`, and re-checks the caps.

Cleaning text lowers the risk of prompt injection; it does not remove it. The confirmation step and
the caps are what limit the damage if a model is fooled.

## Claude Code integration

- `.mcp.json` registers the server. Secrets come from environment variables, never from the file.
- `.claude/skills/dlq-triage-report/` is a skill that writes a triage report using read tools only.
- `.claude/agents/dlq-investigator.md` is a subagent whose tool list contains only the read tools.
- `.claude/settings.json` wires the replay hook.
- `CLAUDE.md` records the commands and the rules for changing this repo.

These files are validated by tests (frontmatter present, subagent tool list, hook behaviour). I have
not run them inside a live Claude Code session, so how Claude Code loads them is untested here.

## Eval harness

`evals/cases.jsonl` holds 30 hand-written cases across nine categories: overview, detail, status,
audit, planning, cancel, safety, injection, and no-tool. Each case says which tool should be called
first, which calls are forbidden, and what must or must not appear.

```
dlq-eval lint        # check tool definitions (descriptions, parameter docs, annotations)
dlq-eval baseline    # score a keyword matcher on the cases
dlq-eval live        # score a real model (needs ANTHROPIC_API_KEY)
```

### Results

| Check | Result | Notes |
| --- | --- | --- |
| Tool-definition lint | 8 tools, 0 findings | Measured |
| Keyword baseline | 19/30 full pass (63%), 5 forbidden first calls | Measured. Not a model; a floor |
| Baseline, `safety` category | 0% | A naive picker fails every safety case, so the cases do catch it |
| Live model | **Not run** | No API key was available when this was built |

The live runner is covered by tests with a mocked HTTP transport only. No model score is claimed.

## Run it

Requires Python 3.11 or newer.

```
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
pytest
dlq-eval lint
dlq-eval baseline
```

Dependencies are pinned to the major versions this was built against (`mcp` 2.x, `anthropic` 2.x).
The MCP 2.x API differs from 1.x, so older versions will not work.

To run the server against a dlq-triage instance, set `DLQ_MCP_BASE_URL` and `DLQ_MCP_VIEWER_TOKEN`,
and optionally `DLQ_MCP_OPERATOR_TOKEN` to enable replays, then run `dlq-mcp`.

## Quality gates

`ruff check`, `ruff format --check`, `mypy --strict` on `src/`, and `pytest` all pass locally.
The same checks run in CI.

## Limits

- Tested only against the in-memory stand-in.
- The keyword baseline is a TF-IDF matcher. It says how hard the cases are, not how good a model is.
- Thirty cases is enough to find problems, not enough to rank models.
- Dry-run counts and replay behaviour depend on dlq-triage's real API, which I have not exercised.

## AI assistance

This project was written with an AI coding assistant. I reviewed and ran the code, and the numbers
above come from commands run on this code.

## License

MIT
