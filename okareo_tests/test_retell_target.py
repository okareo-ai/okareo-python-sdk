"""Unit tests for RetellVoiceTarget, a voice target for an agent built on Retell AI."""

import pytest

from okareo.model_under_test import RetellVoiceTarget, Target


class TestRetellVoiceTargetParams:
    def test_params_emit_the_retell_format(self) -> None:
        vt = RetellVoiceTarget(
            agent_id="agent_abc",
            retell_api_key="key_123",
            retell_dynamic_variables={"brand_name": "{scenario_input.brand_name}"},
            max_parallel_requests=3,
        )
        params = vt.params()
        assert params == {
            "type": "voice",
            "edge_type": "webrtc",
            "platform": "retell",
            "agent_id": "agent_abc",
            "retell_api_key": "key_123",
            "retell_dynamic_variables": {"brand_name": "{scenario_input.brand_name}"},
            "max_parallel_requests": 3,
        }

    def test_key_and_variables_are_left_out_when_unset(self) -> None:
        params = RetellVoiceTarget(agent_id="agent_abc").params()
        assert params == {
            "type": "voice",
            "edge_type": "webrtc",
            "platform": "retell",
            "agent_id": "agent_abc",
            "max_parallel_requests": None,
        }

    def test_an_empty_map_is_not_sent(self) -> None:
        params = RetellVoiceTarget(
            agent_id="agent_abc", retell_dynamic_variables={}
        ).params()
        assert "retell_dynamic_variables" not in params

    def test_agent_id_may_be_a_template(self) -> None:
        vt = RetellVoiceTarget(agent_id="{scenario_input.agent_id}")
        assert vt.params()["agent_id"] == "{scenario_input.agent_id}"

    def test_agent_id_is_trimmed(self) -> None:
        assert RetellVoiceTarget(agent_id="  agent_abc ").params()["agent_id"] == (
            "agent_abc"
        )

    def test_numbers_and_bools_are_sent_as_given(self) -> None:
        variables = {"seats": 4, "ratio": 0.5, "vip": True}
        vt = RetellVoiceTarget(agent_id="a", retell_dynamic_variables=variables)
        assert vt.params()["retell_dynamic_variables"] == variables

    def test_variable_names_are_trimmed(self) -> None:
        vt = RetellVoiceTarget(
            agent_id="a", retell_dynamic_variables={" brand_name ": "Acme"}
        )
        assert vt.params()["retell_dynamic_variables"] == {"brand_name": "Acme"}

    def test_retells_own_variables_pass_through(self) -> None:
        variables = {"greeting": "It is {{current_time}} at {scenario_input.store}"}
        vt = RetellVoiceTarget(agent_id="a", retell_dynamic_variables=variables)
        assert vt.params()["retell_dynamic_variables"] == variables

    def test_json_braces_and_paths_are_accepted(self) -> None:
        variables = {
            "profile": '{"tier": "gold"}',
            "tier": "{scenario_input.account.tier}",
            "first_item": "{scenario_input.items[0]}",
            "legacy": "{input}",
        }
        vt = RetellVoiceTarget(agent_id="a", retell_dynamic_variables=variables)
        assert vt.params()["retell_dynamic_variables"] == variables

    def test_params_returns_a_copy_of_the_map(self) -> None:
        vt = RetellVoiceTarget(agent_id="a", retell_dynamic_variables={"x": "1"})
        vt.params()["retell_dynamic_variables"]["x"] = "changed"
        assert vt.params()["retell_dynamic_variables"] == {"x": "1"}


class TestRetellVoiceTargetSensitiveFields:
    def test_the_api_key_is_sensitive(self) -> None:
        vt = RetellVoiceTarget(agent_id="a", retell_api_key="key_123")
        assert vt.get_sensitive_fields() == ["retell_api_key"]

    def test_nothing_is_sensitive_without_a_key(self) -> None:
        assert RetellVoiceTarget(agent_id="a").get_sensitive_fields() == []

    def test_target_to_dict_promotes_the_key(self) -> None:
        t = Target(
            name="Support agent",
            target=RetellVoiceTarget(
                agent_id="agent_abc",
                retell_api_key="key_123",
                retell_dynamic_variables={"region": "US"},
            ),
        )
        d = t.to_dict()
        assert d["name"] == "Support agent"
        assert d["target"]["edge_type"] == "webrtc"
        assert d["target"]["platform"] == "retell"
        assert d["target"]["retell_dynamic_variables"] == {"region": "US"}
        assert d["sensitive_fields"] == ["retell_api_key"]

    def test_target_to_dict_without_a_key(self) -> None:
        d = Target(name="t", target=RetellVoiceTarget(agent_id="a")).to_dict()
        assert "sensitive_fields" not in d


class TestRetellVoiceTargetRefusals:
    @pytest.mark.parametrize("agent_id", ["", "   "])
    def test_requires_an_agent_id(self, agent_id: str) -> None:
        with pytest.raises(ValueError, match="requires agent_id"):
            RetellVoiceTarget(agent_id=agent_id)

    def test_the_map_must_be_a_dict(self) -> None:
        with pytest.raises(TypeError, match="must be a dict"):
            RetellVoiceTarget(
                agent_id="a", retell_dynamic_variables=["brand_name"]  # type: ignore[arg-type]
            )

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("", "blank name"),
            ("   ", "blank name"),
            ("{{brand_name}}", "remove the braces: brand_name"),
            ("{brand_name}", "remove the braces: brand_name"),
            ("{}", "without braces"),
            ("{scenario_input.brand}", "is a scenario template"),
        ],
    )
    def test_name_mistakes(self, name: str, expected: str) -> None:
        with pytest.raises(ValueError, match=expected):
            RetellVoiceTarget(agent_id="a", retell_dynamic_variables={name: "x"})

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, "has no value"),
            ("", "is empty"),
            ("   ", "is empty"),
            ({"a": 1}, "object or a list"),
            (["a"], "object or a list"),
            (b"bytes", "must be text"),
            ("{{scenario_input.brand}}", "use single braces"),
            ("${scenario_input.brand}", 'remove the "\\$"'),
            ("<scenario_input.brand>", "not angle brackets"),
            ("{ scenario_input.brand }", "remove the spaces"),
            ("{{ input }}", "use single braces"),
        ],
    )
    def test_value_mistakes(self, value: object, expected: str) -> None:
        with pytest.raises(ValueError, match=expected):
            RetellVoiceTarget(agent_id="a", retell_dynamic_variables={"brand": value})

    def test_names_that_collide_once_trimmed(self) -> None:
        with pytest.raises(ValueError, match="Two variables are named 'brand'"):
            RetellVoiceTarget(
                agent_id="a", retell_dynamic_variables={"brand": "x", " brand": "y"}
            )

    def test_names_differing_in_case_are_two_variables(self) -> None:
        variables = {"brand_name": "x", "Brand_Name": "y"}
        vt = RetellVoiceTarget(agent_id="a", retell_dynamic_variables=variables)
        assert vt.params()["retell_dynamic_variables"] == variables

    def test_every_mistake_is_named_at_once(self) -> None:
        with pytest.raises(ValueError) as raised:
            RetellVoiceTarget(
                agent_id="a",
                retell_dynamic_variables={"{{brand}}": "x", "region": "", "tier": None},
            )
        message = str(raised.value)
        assert message.startswith("retell_dynamic_variables has 3 mistakes.")
        assert "'{{brand}}'" in message
        assert "'region'" in message
        assert "'tier'" in message

    def test_other_names_in_wrong_brackets_are_left_alone(self) -> None:
        # Only a scenario template in the wrong brackets is a mistake; any other
        # name in braces may be Retell's own variable or plain text.
        variables = {"note": "<b>hello</b> ${price} { not a template }"}
        vt = RetellVoiceTarget(agent_id="a", retell_dynamic_variables=variables)
        assert vt.params()["retell_dynamic_variables"] == variables
