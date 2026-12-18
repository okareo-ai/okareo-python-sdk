"""The rules a Retell Target's dynamic variables meet, checked when the Target is built.

They are the Okareo app's rules, so a map the app refuses is refused here too. Each one catches a
mistake that would otherwise go unnoticed, because the call still runs on the agent's defaults: a
name written in braces, as a Retell prompt writes it, sets a variable the prompt never reads, and an
empty value is sent as one, which blanks the variable instead of keeping the agent's default.
"""

import re
from typing import Any, Dict, List, Optional

# The names a template in a value fills from the scenario row: `scenario_input` and its older
# alias `input`. Any other name in braces is Retell's own, such as `{{current_time}}`, and is sent
# as written.
_ROW_TEMPLATE_ROOTS = ("scenario_input", "input")

# A scenario template written in another template language's brackets, and what to type instead,
# in the app's order: `{{x}}` and `${x}` are named for what they are before the spaces rule looks,
# and that rule applies only when there are spaces to remove.
_WRONG_BRACKETS = (
    (re.compile(r"\{\{(\s*)([^{}]+?)(\s*)\}\}"), "use single braces", False),
    (re.compile(r"\$\{(\s*)([^{}]+?)(\s*)\}"), 'remove the "$"', False),
    (re.compile(r"<(\s*)([^<>]+?)(\s*)>"), "use braces, not angle brackets", False),
    (
        re.compile(r"\{(\s*)([^{}]+?)(\s*)\}"),
        "remove the spaces inside the braces",
        True,
    ),
)

_EXAMPLE = '{"brand_name": "{scenario_input.brand_name}"}'


def _root(token: str) -> str:
    return re.split(r"[.\[]", token.strip(), maxsplit=1)[0]


def _wrong_brackets(value: str) -> Optional[str]:
    for pattern, fix, needs_spaces in _WRONG_BRACKETS:
        for match in pattern.finditer(value):
            before, inner, after = match.groups()
            if needs_spaces and not before and not after:
                continue
            if _root(inner) in _ROW_TEMPLATE_ROOTS:
                return f"{fix}: {{{inner}}}."
    return None


def _name_mistake(name: str) -> Optional[str]:
    bare_name = name.strip()
    if not bare_name:
        return (
            "A variable has a blank name. Name it as your Retell prompt does, e.g. brand_name, "
            "or remove it."
        )
    if "{" not in bare_name and "}" not in bare_name:
        return None
    bare = re.sub(r"[{}]", "", bare_name).strip()
    if not bare:
        return f"Variable name {name!r}: enter the variable's name without braces, e.g. brand_name."
    if _root(bare) in _ROW_TEMPLATE_ROOTS:
        return (
            f"Variable name {name!r} is a scenario template, which belongs in the value: put "
            f"{{{bare}}} in the value, and name the variable as your Retell prompt does, "
            f"e.g. {_EXAMPLE}."
        )
    return (
        f"Variable name {name!r}: remove the braces: {bare}. A Retell prompt writes "
        f"{{{{{bare}}}}}, and the variable's name is {bare}."
    )


def _value_mistake(name: str, value: Any) -> Optional[str]:
    if value is None:
        return (
            f"Variable {name!r} has no value (None). Give it a value, or remove the variable to "
            "keep the agent's default."
        )
    if isinstance(value, (dict, list, tuple)):
        return f"Variable {name!r} is an object or a list. A value is text, a number, or a bool."
    if isinstance(value, (bool, int, float)):
        return None
    if not isinstance(value, str):
        return f"Variable {name!r} must be text, a number, or a bool."
    if not value.strip():
        return (
            f"Variable {name!r} is empty. Give it a value, or remove the variable to keep the "
            "agent's default."
        )
    mistake = _wrong_brackets(value)
    return f"Variable {name!r}: {mistake}" if mistake else None


def checked_retell_variables(variables: Any) -> Dict[str, Any]:
    """The map as it is sent, names trimmed; raises `ValueError` naming every mistake in it, or
    `TypeError` when it is not a dict.

    Names are matched exactly once trimmed, as Retell matches them: `brand_name` and `Brand_Name`
    are two variables.
    """
    if not isinstance(variables, dict):
        raise TypeError(
            "retell_dynamic_variables must be a dict of variable name to value, "
            f"e.g. {_EXAMPLE}."
        )
    mistakes: List[str] = []
    trimmed: Dict[str, Any] = {}
    for raw_name, value in variables.items():
        if not isinstance(raw_name, str):
            mistakes.append(f"Variable name {raw_name!r} must be text.")
            continue
        name = raw_name.strip()
        name_mistake = _name_mistake(raw_name)
        if name_mistake:
            mistakes.append(name_mistake)
        elif name in trimmed:
            mistakes.append(
                f"Two variables are named {name!r} once their spaces are trimmed. "
                "Remove one of the two."
            )
        value_mistake = _value_mistake(name, value)
        if value_mistake:
            mistakes.append(value_mistake)
        trimmed[name] = value
    if mistakes:
        count = "a mistake" if len(mistakes) == 1 else f"{len(mistakes)} mistakes"
        raise ValueError(f"retell_dynamic_variables has {count}. " + " ".join(mistakes))
    return trimmed
