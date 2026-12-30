# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Deprecated

- `Driver(model_id=..., temperature=...)`, `MultiTurnDriver(driver_model_id=...,
  driver_temperature=...)` and `generate_driver_prompt(..., temperature=...)`: Okareo picks the
  model and the temperature of every Driver, so these arguments are ignored. Code that passes them
  keeps working: the value is not sent, and the call emits one `DeprecationWarning`. The
  `model_id` and `temperature` attributes of a `Driver` are always None. They will be removed in a
  future release.
- `BargeInAugmentation.replacement_text`: Okareo ignores it. Setting it now warns
  (`FutureWarning`); it will be removed in a future release. Use `utterance` for exact words.
- `NoiseAugmentation.probability`: Okareo ignores it, since noise plays for the whole call.
  Setting it now warns (`FutureWarning`); it will be removed in a future release.

### Added

- `ModelUnderTest.close()`, and `ModelUnderTest` as a context manager
  (`with okareo.register_model(...) as model:`): delivers the datapoints queued by
  `add_data_point_async`, then stops the background thread that sends them. `close()`
  waits until delivery finishes, as `flush()` does. A request that stalls with no reply
  holds it for as long as the stall lasts, which can be forever when the client has no
  timeout. Code that must not block, such as a server, passes `close(timeout=...)`: it
  waits at most that many seconds. If datapoints are still unsent when `close()`
  returns, it logs a warning on the `okareo.async_utils` logger with their count.
  `close()` prints nothing, so it is safe inside a stdio MCP server, and calling it
  twice is fine.
- `delete_datapoint(datapoint_id)` on `Okareo`: deletes one datapoint and what is stored with it
  (its check results, metadata, trace, notes and any recorded voice audio). A datapoint that
  belongs to a test run is refused; those are removed by deleting the test run. A refusal (in a
  test run, or no such datapoint) raises `ValueError` with Okareo's reason.
- A Driver's `steps` can end with a Prompt step, `{"prompt": True}`, in place of `end_conversation`:
  the steps before it play word for word, then the Driver's `prompt_template` runs the rest of the
  conversation. Needs a server that accepts the Prompt step; older servers answer 422.
- `response_context_token_path` on `SessionConfig`, `TurnConfig` and `EndSessionConfig`: the
  JSONPath to the context token, your API's own id for the conversation (often called a session
  ID or conversation ID). `response_session_id_path` still works and reads the same value; giving
  both with different paths raises `ValueError`. What is sent to Okareo does not change. The
  custom multiturn Target docstrings and the `start_session` errors now say context token; the
  `invoke` and `end_session` parameter keeps its name, `session_id`.
- Outbound simulations, for an agent that places calls instead of answering them.
  `ReceivingPhoneTarget` is a voice target with nothing to dial, and four methods on `Okareo`
  run it: `start_outbound_simulation(...)` assigns an Okareo phone number for the agent to call
  while the simulation is on (a Driver answers each call), `get_outbound_simulation(test_run_id)`
  reports whether it is on and how many calls it has answered, `find_outbound_simulations()`
  lists those that are on, and `stop_outbound_simulation(test_run_id)` turns one off and gives
  the number back. Results are read like any other run once it is off. A refused request
  (trial plan, too many on, no number free) raises `ValueError` with the reason.
- `bind_listener(nc, invoke_id)`, an optional method on a custom multiturn Target's class: the
  SDK's listener hands it the Run's NATS connection and invoke id once its subscription is in
  place, before the Run starts, on the listener's own event loop. It returns None, or a release
  that the listener runs before it closes the connection. A bind that fails stops the Run from
  starting, saying so. Targets without the method are answered and stopped as before. For any
  custom multiturn Target, a listener still running after the stop has waited for it now says
  so in one log line. New names:
  `okareo.model_under_test.LISTENER_BIND_HOOK` (present in an SDK that calls the method; check it
  before relying on it), `okareo.listener_binding` with the `BindsListener` Protocol and the
  `ListenerRelease` type, and `okareo.error.ListenerBindError`, the cause of the `TestRunError`
  when the bind fails.
- Per-turn augmentation plans: `Augmentation(plan={key: [AugmentationConfig, ...]})` schedules
  augmentations by the caller's turns (counted from 1), reusing the strategy classes. A key is a
  turn (`2`), a range (`"2-4"`) or a turn to the end of the call (`"5-"`). Each entry is sent as
  `{"type": ..., <fields>}`, with `type` taken from its class. Each turn takes one augmentation on
  what the caller says and one on the agent's reply; Okareo enforces the rules. Needs a server with
  plan support: older servers reject the `plan` key.
- `utterance` (exact words, no LLM call) on `DirectedSpeechAugmentation` and
  `SecondarySpeakerAugmentation`; `BargeInAugmentation.utterance` is now honored.
- `hold_timeout_ms` and `silence_timeout_ms` on `Simulation` and `Okareo.run_simulation`
  (voice only). `hold_timeout_ms` hangs up once the agent has produced no recognizable
  speech -- hold music, ringing, dead air -- for that long (10-600 s); the clock starts
  once the caller's line has finished and restarts whenever the agent says something
  recognizable. `silence_timeout_ms` is the existing target reply timeout, now settable
  from the SDK (0.5-30 s). Omitted means the Target's own setting if it has one, else the
  platform default (10 s) for `silence_timeout_ms` and off for `hold_timeout_ms`. Neither
  is sent unless set.
- `interrupt`, `min_offset_ms`, `max_offset_ms` and `seed` on `DirectedSpeechAugmentation` and
  `SecondarySpeakerAugmentation`: with `interrupt=True` the background remark plays over the
  agent's next reply instead of in the caller's turn, starting `min_offset_ms`..`max_offset_ms`
  after the agent starts speaking (barge-in's window, 200-600 ms by default). It does not take a
  turn. Offsets are only valid with `interrupt`, and `inter_speaker_pause_ms` only without it.
- `wait_for_test_run` on `Okareo` and `ModelUnderTest`: block until a submitted Run is
  FINISHED, polling with short requests (each poll has its own 30 s timeout, a failed poll is
  logged and retried). Raises `TestRunError` with the server's failure message on FAILED.
  Companion to `run_simulation(..., submit=True)` and `submit_test`.
- The custom multi-turn listener logs its connection events: connect, disconnect, reconnect
  (with the gap), close, the server's end-of-run close, and a summary on exit.
- `DropoutAugmentation` voice simulation augmentation (`Augmentation(dropout=...)`): with
  the given `probability` per caller turn, the driver says nothing for the whole turn, so the
  target hears dead air and must recover. Combines with `noise`; not with other strategies.

- Client-level Project (project separation): `Okareo(..., project=...)` and
  `set_project()` scope every call without repeating `project_id`; precedence is
  per-call / explicitly-set field, then client-level, then the server default.
  Both accept a Project **name** or its id — `Okareo(api_key=KEY, project="Support Team")`
  — since Project names are unique per organization. Names match case-insensitively
  and ignore surrounding whitespace. A name or id that matches nothing fails at
  construction with a message listing every available Project.
- Project lifecycle: `get_project()`, `update_project()`, `archive_project()`,
  `unarchive_project()`.
  Archiving is reversible and only hides a Project from the picker — it restricts
  nothing. The default ("Global") Project cannot be renamed or archived.
- `create_project()` and `update_project()` reject a Project name with leading or
  trailing whitespace locally, before the request — the same rule the server
  applies, without the round trip.
- `calibrate_check()`: try a draft Check against a finished Test Run without saving
  anything. Returns, per Test Datapoint, what the Check would have returned and the
  arguments that went into it — so you can see whether a variable was even populated
  before trusting a verdict. Accepts a `ModelBasedCheck` / `CodeBasedCheck` instance or
  a raw `check_config` dict, which is sent and echoed back verbatim. `inspect_only=True`
  returns the arguments alone and makes no judge calls.
- `CheckOutputType.ANALYSIS`, the third model-check output type the platform supports
  (free-form text rather than a score). Analysis Checks were previously not
  constructible from the SDK.

### Changed

- `ModelUnderTest` starts its datapoint thread on the first `add_data_point_async`, not
  when the model is built, so a model that queues no datapoints costs no thread.
  `worker_thread` is `None` until then. After `close()` or `flush()`,
  `add_data_point_async` returns `False` and queues nothing; a datapoint queued after
  `flush()` was never delivered before either.
- The datapoint thread's "Queue is full, data points might get dropped." and "Error
  performing async call" messages go to the `okareo.async_utils` logger as warnings
  (the error with its exception) instead of stdout, which a stdio MCP server reserves
  for its protocol. `flush()` still prints "Shutting down".
- `run_test` and `submit_test` log their start errors (an unexpected status, an error
  response, an empty response) as warnings on the `okareo.model_under_test` logger
  instead of printing them. They raise the same exceptions as before.
- `add_data_point` logs "Empty response from API" as a warning on the
  `okareo.model_under_test` logger instead of printing it. It fails the same way as
  before.
- `Okareo(..., timeout=...)` now applies the timeout, which it used to ignore, to every
  request that does not set its own, including the Project lookup the constructor
  makes. These calls set their own timeout, which replaces the client's:
  `calibrate_check` (its `timeout` argument, 720 s by default),
  `download_call_recording`, `download_voice` and `ingest_conversations` (120 s each),
  and the Run status polls in `wait_for_test_run` (30 s each).
  **If you already pass `timeout=`, a call that holds its request open while the server
  works is now cut off when it takes longer than that value.** These calls are
  `run_test`, `run_simulation`, `evaluate`, `re_evaluate`, `generate_scenario_set`,
  `generate_check`, `generate_driver_prompt` and `create_trace_eval`. Pass no timeout,
  or one longer than the longest of them. The default is now `None` (no timeout),
  which is what every client already had.
  `HTTPX_TIME_OUT` stays in `okareo.common`, but the client does not read it.
- Model-based Check prompts may only use the current template variables. Okareo now
  rejects any other placeholder when a Check is saved, including the legacy aliases.
  Replace `{generation}` with `{model_output}`, `{input}` with `{scenario_input}`, and
  `{result}` with `{scenario_result}`. `{audio_messages}` and `{audio_output}` have no
  replacement — remove them, since audio is injected as multimodal content rather than
  through a placeholder. Docstrings and example notebooks now use the current names, and
  `ModelBasedCheck`'s docstring lists the full set. Stored Checks keep evaluating
  exactly as before; the strictness is felt on save, not on run.

- Once the project-separation backend is deployed, search endpoints that
  previously returned organization-wide results when `project_id` was omitted
  (`find_datapoints`, `find_datapoints_filter`, `find_test_runs`, and voice
  integration listing) resolve to the **default Project** instead. Every
  organization currently has exactly one Project, so existing scripts see the
  same data — but scripts that relied on omitted-project meaning "everything"
  should pass an explicit `project_id` once they use multiple Projects.
- `ingest_conversations` accepts an omitted `project_id` when a client-level
  Project is set, and raises a clear error when neither is available.

### Removed

- `OKAREO_DEFAULT_DRIVER_TEMPERATURE`, and the check that a Driver temperature is a number.
  In the generated client, `model_id` on `DriverModelResponse`, `VoiceDriverModelResponse` and
  `DriverModelSchema`, and `temperature` on `TestDriverRequest`. A Driver reply keeps
  `temperature`: the temperature Okareo runs the Driver at.
- `QdrantDB`: Okareo no longer supports Qdrant retrieval Targets. The server refuses a Target
  or a run that names Qdrant with "Qdrant retrieval Targets are no longer supported." Use
  a `CustomModel` for the vector database.
- `PineconeDb`: Okareo no longer supports Pinecone retrieval Targets. A request that names
  Pinecone gets a 422 from the server: "Pinecone retrieval Targets are no longer supported."
  A retrieval run on a Target without a `CustomModel` raises an error in the SDK before it
  sends the run: "A retrieval run needs a CustomModel for the vector database." This
  includes a Target registered with `PineconeDb` before this release. Use a `CustomModel`
  for the vector database.
- `OpenAIModel`, `GenerationModel` and `CohereModel`: Okareo no longer supports prompt-based
  Targets. The server refuses to register one with a 422: "Prompt-based Targets are no longer
  supported." A run on a stored prompt-based Target gets a 400 with the same sentence.
  `Target` and `MultiTurnDriver` no longer accept these classes. A Target is now your own
  system: use a `CustomModel` that calls your model for an evaluation, and a
  `CustomMultiturnTarget`, a `CustomEndpointTarget` or a voice Target for a simulation.
- `OpenAIVoiceTarget` and `DeepgramVoiceTarget`: these are prompt-based voice Targets, and the
  server refuses them with the same sentence. `Target` and `MultiTurnDriver` no longer accept
  them. To simulate calls to your own voice agent, use a `PhoneTarget`, a `TwilioVoiceTarget`,
  a `SipTarget`, a `VonagePhoneTarget` or a `TelnyxPhoneTarget`.
- The check in `run_test` and `submit_test` that the number of models matches the number of API
  keys ("Number of models and API keys does not match"). `run_test` raised it as a
  `TestRunError` and `submit_test` raised it as a `MissingApiKeyError`. No Target needs an API
  key from the SDK now, so the check guarded nothing. `MissingApiKeyError` stays importable from
  `okareo.error`.
- `OpenAIAssistantModel` and the `openai_assistant` Target type. OpenAI shut down the
  Assistants API on 2026-08-26 — `/v1/assistants`, `/v1/threads`, and `/v1/threads/runs`
  now return errors, with no grace period — so this Target type can no longer run.
  Use `CustomEndpointTarget` to point at a hosted agent.
- References to retired predefined checks (`is_best_option`, `is_code_functional`,
  `does_code_compile`, `contains_all_imports`), which are no longer available in
  the Okareo platform.

### Fixed

- Every `ModelUnderTest` started a background thread when it was built, and the thread
  ran until the process exited, keeping the model and its HTTP client in memory. A
  process that builds a model per request leaked a thread and its memory each time. The
  thread now starts on the first queued datapoint and stops on `close()`.
- A Driver step's `audio` reaches Okareo. On a voice call, a `message` or `end_conversation` step
  in a Driver's `steps` can name a stored audio file (`"audio"`: the file's id or file URL) that
  plays in place of synthesized speech. `create_or_update_driver` and `run_simulation` dropped
  the field from steps written on a `Driver`, so the words were synthesized instead, with no
  error. Steps read from a scenario row were not affected.
- A `Driver` built without a `temperature` now gets Okareo's default, 0.8 (what the Okareo
  app gives a new Driver), instead of an SDK-only 0.6. This also covers the Driver
  `run_simulation` registers when none is passed. `Driver.temperature` now defaults to
  `None`; `temperature=None` sends 0.8 instead of a null the API rejected. An explicit
  temperature is sent as given.
- `submit_test` for custom multi-turn Targets (`CustomMultiturnTarget`,
  `CustomMultiturnTargetAsync`) stopped the client-side listener as soon as the submit call
  returned, so every later turn of the Run failed with "no responders". The listener now stays
  up until `wait_for_test_run` sees the Run end, or its own status check does, or the server
  sends a close. It is a daemon thread: keep the process alive until the Run ends. The silent
  fallback to `run_test` is gone.

- `run_simulation(..., tags=[...])` now applies the tags to the test run it creates.
  They were previously accepted and silently discarded, so the run came back with
  `tags: []` and was not findable via `find_test_runs(tags=[...])`.
  `ModelUnderTest.run_test` / `submit_test` also accept `tags` now.
- Example code-based check fixtures now declare `check_type` explicitly, matching the
  output-type requirement for code-based checks (a check returning `CheckResponse`
  otherwise fails output-type inference).

## [0.0.133] - 2026-06-09

### Added

- Voice SDK methods: generate_driver_prompt, find_test_runs, re_evaluate, download_call_recording
- PhoneTarget for simplified phone/voice target registration
- Augmentation parameter support in run_simulation
- Voice monitoring and augmentation interfaces

### Fixed

- Raw httpx methods now honor base_path constructor argument
- find_datapoints methods raise on ErrorResponse instead of returning it

[Unreleased]: https://github.com/okareo-ai/okareo-python-sdk/compare/v0.0.133...HEAD
[0.0.133]: https://github.com/okareo-ai/okareo-python-sdk/compare/v0.0.132...v0.0.133
