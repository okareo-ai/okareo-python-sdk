import inspect
from abc import ABC, abstractmethod
from enum import Enum
from typing import Optional, Union

from attrs import define as _attrs_define


@_attrs_define
class CheckResponse:
    """Response object for code-based checks.

    Attributes:
        score: The numeric or boolean result of the check.
        explanation: Optional string explanation for the score, if applicable.
        metadata: Optional dictionary containing metadata about the check. E.g., output tokens, input tokens, latency, cost, etc.
    """

    score: Union[bool, int, float]
    explanation: Optional[str] = None
    metadata: Optional[dict] = None


class BaseCheck(ABC):
    """
    Base class for defining checks
    """

    @staticmethod
    @abstractmethod
    def evaluate(
        model_output: str,
        scenario_input: str,
        scenario_result: str,
        metadata: dict,
        model_input: str,
    ) -> Union[bool, int, float, CheckResponse, tuple[Union[bool, int, float], str]]:
        """
        Evaluate your model output, scenario input, scenario result, metadata, and model_input to determine if the data should pass or fail the check.
        """

    def check_config(self) -> dict:
        """
        Returns a dictionary of configuration parameters that will be passed to the API.
        """
        return {}


class CheckOutputType(Enum):
    """
    Enum for the type of output that the check will produce. This is used in ModelBasedCheck.
    """

    SCORE = "score"
    PASS_FAIL = "pass_fail"
    ANALYSIS = "analysis"


class ModelBasedCheck(BaseCheck):
    """
    Check that uses a prompt template to evaluate the data.

    The prompt template should be a string that includes at least one of
    the following placeholders, which will be replaced with the actual values:
    - `{message_history}` -> the whole conversation, ending with the agent's last response
    - `{scenario_input}` -> the input from your Scenario row
    - `{scenario_result}` -> the expected result from your Scenario row
    - `{model_output_metadata}` -> a simulation's per-turn execution record, keyed by turn index
    - `{user_metadata}` -> the datapoint's metadata; name one key with `{user_metadata.KEY}`
    - `{linked_simulation.message_history}` -> for a check that runs on a trace, the conversation
      of the Okareo Simulation the trace is linked to

    To judge a conversation, use `{message_history}`. Okareo also accepts `{tool_calls}` and
    `{tools}` (the agent's tool calls and tool definitions), `{model_output}` (the agent's last
    message only), `{model_input}` and `{simulation_message_history}` (the same value as
    `{linked_simulation.message_history}`).

    Okareo rejects any other placeholder, including the legacy aliases.
    Replace `{generation}` with `{message_history}`, `{input}` with `{scenario_input}`, and
    `{result}` with `{scenario_result}`. `{audio_messages}` and `{audio_output}` have no
    replacement — remove them: audio is injected as multimodal content, not through a
    placeholder. A rejected prompt fails on save; it is not accepted and quietly ignored.

    Example of a template, with one made-up example that passes and one that fails:

    ```
    Did the agent answer the user's question? Return true if it did and false if it did not.

    <Examples>

    # Message History:
    [{'role': 'user', 'content': 'What are your hours?'}, {'role': 'assistant', 'content': 'We are open 9 am to 5 pm.'}]

    Result: true
    Explanation: The agent gave the hours the user asked for.

    # Message History:
    [{'role': 'user', 'content': 'What are your hours?'}, {'role': 'assistant', 'content': 'Thanks for reaching out!'}]

    Result: false
    Explanation: The agent did not give the hours.

    </Examples>

    # Message History:
    {message_history}
    ```

    The check output type should be one of the following:
    - CheckOutputType.SCORE -> this template should ask prompt the model a score (single number)
    - CheckOutputType.PASS_FAIL -> this template should say which outcome returns true and which returns false
    - CheckOutputType.ANALYSIS -> this template should prompt the model for free-form text rather than a score

    The 'is_audio' flag indicates whether the check is meant to evaluate audio data. If True, the system will handle
    the audio data before passing it to the check, meaning you do not need to add any audio-specific prompt template
    placeholders for this check.
    """

    def __init__(
        self, prompt_template: str, check_type: CheckOutputType, is_audio: bool = False
    ):
        """Initialize the check with a prompt template and check type"""
        self.prompt_template = prompt_template
        self.check_type = check_type.value
        self.is_audio = is_audio

    def check_config(self) -> dict:
        return {
            "prompt_template": self.prompt_template,
            "type": self.check_type,
            "audio": self.is_audio,
        }

    @staticmethod
    def evaluate(
        model_output: str,
        scenario_input: str,
        scenario_result: str,
        metadata: dict,
        model_input: str,
    ) -> CheckResponse:
        raise NotImplementedError("Evaluate method is handled on server.")


class CodeBasedCheck(BaseCheck):
    """
    A check that uses code to evaluate the data

    To use this check:
    1. Create a new Python file (not in a notebook).
    2. In this file, define a class named 'Check' that inherits from CodeBasedCheck.
    3. Implement the `evaluate` method in your Check class.
    4. Include any additional code used by your check in the same file.

    The output type (pass/fail vs. score) is inferred by the server from the value
    your `evaluate` method returns, so you do not need to declare it.

    Example:
    ```python
    # In my_custom_check.py
    from okareo.checks import CodeBasedCheck, CheckResponse

    class Check(CodeBasedCheck):
        @staticmethod
        def evaluate(
            model_output: str, scenario_input: str, scenario_result: str, metadata: dict, model_input: str
        ) -> CheckResponse:
            # Your code here
            return CheckResponse(score=True, explanation="This is an explanation of my score.")
    ```

    The `evaluate` method parameters can be any subset of the possible parameters.
    For example, if your check only needs `model_output` and `model_input`, then you can write a method like this:
    ```python
    def evaluate(
        model_output: str, model_input: str
    ) -> CheckResponse:
        # ...your check logic here...
    ```
    """

    def check_config(self) -> dict:
        module = inspect.getmodule(self)
        if module is None:
            raise ValueError("Unable to find module for check class")
        try:
            source = inspect.getsource(module)
        except OSError as e:
            raise ValueError(
                "Unable to read source code for check class. Please place the check class in a separate file."
            ) from e
        return {"code_contents": source}
