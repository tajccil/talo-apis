# 03 · Chat / automation pipeline

The single chat surface routes a natural-language message to the right tool,
fills missing parameters by asking, runs read tools immediately, and gates every
write behind explicit approval. Multi-step requests go through the orchestrator.
Code: `backend/app/automation/` + `backend/app/api/automation.py`.

## One chat turn

```mermaid
flowchart TD
    msg(["User message"]) --> entry{"Entry point"}
    entry -->|"one-shot"| interpret["POST /interpret<br/>rank tool suggestions"]
    entry -->|"conversational"| collect["POST /collect (or /chat/stream)"]
    entry -->|"multi-task"| orch["POST /orchestrate"]

    collect --> route{"Route the intent"}
    route -->|"LLM assist on"| llm["llm_extractor (Gemini)<br/>route + extract fields"]
    route -->|"no key / fallback"| rules["intent_router (deterministic keywords)"]
    llm --> merged
    rules --> merged

    merged["intent + collected fields"] --> complete{"All required<br/>fields present?"}
    complete -->|"no"| ask["ask a slot-filling question<br/>(returns questions + state)"]
    ask -.->|"user replies, echo state"| collect
    complete -->|"yes"| mode{"Tool mode?"}

    mode -->|"read"| exec["POST /execute → run now"]
    mode -->|"write"| preview["POST /execute → preview only<br/>(nothing mutated)"]
    preview --> approve["POST /approve → run<br/>execution_policy enforces confirmed=True"]

    exec --> result
    approve --> result
    result(["Result rendered as text/cards"])

    subgraph nonllm["off-topic / prose"]
        smalltalk["smalltalk · vision (attachments) · memory-informed reply"]
    end
    route -.->|"no tool matches"| smalltalk --> result
```

## Tool catalog (per connector)

```mermaid
flowchart LR
    reg["tool_registry<br/>catalog() + run_read / prepare_write / execute_write"]
    reg --> g["Google<br/>gmail · calendar · tasks · contacts · meet"]
    reg --> loc["Maps/location<br/>search · directions · distance · geocode · reverse · nearby"]
    reg --> wx["Weather<br/>current · forecast"]
    reg --> trv["Travel<br/>plan_trip"]
    reg --> ms["Microsoft<br/>outlook calendar/mail/contacts · to-do · onenote · teams"]

    exec["/execute · /approve"] --> policy["execution_policy.run<br/>READ = now · WRITE = preview→approve"]
    policy --> reg
    reg --> conn["connectors → Google APIs / Microsoft Graph"]
```

## Orchestrator (multi-task)

```mermaid
flowchart TD
    o(["POST /orchestrate"]) --> split["intent_analyzer splits into N tasks"]
    split --> one{"single task?"}
    one -->|"yes"| fall["return single_task → client uses /collect"]
    one -->|"no"| plan["task_planner + dependency_rules<br/>create OrchestrationRun (DB)"]
    plan --> adv["engine.advance: run one ready batch<br/>(ThreadPoolExecutor, app-context per task)"]
    adv --> st{"run status"}
    st -->|"awaiting_confirmation"| confirm["POST /&lt;run&gt;/confirm {approve}"]
    st -->|"awaiting_input"| provide["POST /&lt;run&gt;/provide {answer}"]
    st -->|"running"| cont["POST /&lt;run&gt;/continue (client polls)"]
    confirm --> adv
    provide --> adv
    cont --> adv
    st -->|"done"| fin(["All tasks resolved"])
```

## Notes

- **Writes never auto-run:** `execution_policy` is the single gate shared by the
  REST API, orchestrator, and MCP server — a write tool requires `confirmed=True`.
- **`/collect` and `/execute` don't call Gemini** for tool *execution*; the LLM is
  used only for routing/extraction/prose. Tool execution hits Google/Graph APIs.
- **Streaming** (`/chat/stream`) and the **async** variant (`/collect/async`) push
  the LLM work onto the worker pool — see [04](04-async-job-queue.md).
