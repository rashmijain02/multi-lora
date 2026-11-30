import unittest

from util.prompts import (
    Hardware,
    ModelProfile,
    apply_chat_template_compat,
    detect_end_token,
    end_id,
    prepare_prompt,
    supervised_example,
)


class CharacterTokenizer:
    def apply_chat_template(self, messages, *, tokenize, add_generation_prompt):
        return "".join(f"[{m['role']}]{m['content']}</end>" for m in messages) + (
            "[assistant]" if add_generation_prompt else "\n"
        )

    def encode(self, text, *, add_special_tokens):
        return [ord(c) for c in text.replace("</end>", "\0")]


class MultiFamilyTokenizer:
    """Configurable tokenizer mimicking Llama-3.2, Phi-4-mini, Gemma, or thinking-mode templates."""

    def __init__(
        self,
        *,
        turn_end: str,
        eos_token: str | None = None,
        trailing: str = "",
        reject_system: bool = False,
        require_no_thinking: bool = False,
    ) -> None:
        self.chat_template = "mock-template"
        self.turn_end = turn_end
        self.eos_token = eos_token or turn_end
        self.trailing = trailing
        self.reject_system = reject_system
        self.require_no_thinking = require_no_thinking
        self._specials = {self.turn_end: 1001}
        if self.eos_token not in self._specials:
            self._specials[self.eos_token] = 1002
        self._inv = {v: k for k, v in self._specials.items()}
        self.all_special_ids = list(self._specials.values())
        self.eos_token_id = self._specials[self.eos_token]
        self.pad_token_id = 0
        self.last_kwargs: dict[str, object] = {}

    def apply_chat_template(self, messages, *, tokenize=False, add_generation_prompt=False, **kwargs):
        self.last_kwargs = dict(kwargs)
        if self.reject_system and any(m["role"] == "system" for m in messages):
            raise ValueError("System role not supported by this chat template")
        if self.require_no_thinking and kwargs.get("enable_thinking") is not False:
            raise AssertionError("Expected enable_thinking=False for thinking-capable template")
        rendered = "".join(
            f"<{m['role']}>{m['content']}{self.turn_end}{self.trailing}" for m in messages
        )
        if add_generation_prompt:
            rendered += "<assistant>"
        return rendered

    def encode(self, text, *, add_special_tokens=False):
        ids: list[int] = []
        idx = 0
        while idx < len(text):
            matched = False
            for tok, tid in self._specials.items():
                if text.startswith(tok, idx):
                    ids.append(tid)
                    idx += len(tok)
                    matched = True
                    break
            if not matched:
                ids.append(ord(text[idx]))
                idx += 1
        return ids

    def convert_ids_to_tokens(self, token_id):
        return self._inv.get(token_id, chr(token_id))


class ReplyPromptTests(unittest.TestCase):
    def test_budget_and_supervision_are_independent_of_target(self):
        tokenizer = CharacterTokenizer()
        hardware = Hardware(max_length=210, completion_tokens=15)
        model = ModelProfile(end_token="</end>")
        conversation = "Latest request.\n" + "Older quote. " * 20
        prompt = prepare_prompt(tokenizer, hardware, conversation)
        self.assertTrue(prompt.truncated)
        self.assertTrue(prompt.conversation.startswith("Latest request."))
        self.assertLessEqual(len(prompt.ids), 195)
        example = supervised_example(tokenizer, model, hardware, prompt, "Yes.")
        self.assertEqual(example["input_ids"][:len(prompt.ids)], list(prompt.ids))
        self.assertEqual(example["labels"][:len(prompt.ids)], [-100] * len(prompt.ids))
        self.assertEqual(example["labels"][len(prompt.ids):], [ord(c) for c in "Yes.\0"])
        self.assertIsNone(supervised_example(tokenizer, model, hardware, prompt, "This reply will not fit"))

    def test_auto_detects_end_token_and_template_quirks_across_model_families(self):
        cases = [
            # Llama 3.2: <|eot_id|> end token, no trailing newline
            ("unsloth/Llama-3.2-3B-Instruct", "<|eot_id|>", "<|eot_id|>", "", False, False),
            # Phi-4-mini: <|end|> turn terminator even though eos_token is <|endoftext|>
            ("microsoft/Phi-4-mini-instruct", "<|end|>", "<|endoftext|>", "\n", False, False),
            # Gemma: <end_of_turn> + trailing newline + system role unsupported
            ("unsloth/gemma-3-4b-it", "<end_of_turn>", "<eos>", "\n", True, False),
            # Thinking-capable template: receives enable_thinking=False
            ("Qwen/Qwen3-4B", "<|im_end|>", "<|im_end|>", "\n", False, True),
        ]
        hardware = Hardware(max_length=512, completion_tokens=64)
        for model_id, turn_end, eos_tok, trailing, reject_sys, req_no_think in cases:
            with self.subTest(model_id=model_id):
                tok = MultiFamilyTokenizer(
                    turn_end=turn_end,
                    eos_token=eos_tok,
                    trailing=trailing,
                    reject_system=reject_sys,
                    require_no_thinking=req_no_think,
                )
                profile = ModelProfile(model_id=model_id)
                self.assertIsNone(profile.end_token)
                detected_str, detected_id = detect_end_token(tok)
                self.assertEqual(detected_str, turn_end)
                self.assertEqual(end_id(tok, profile), detected_id)
                prompt = prepare_prompt(tok, hardware, "Can you send the schedule?")
                example = supervised_example(tok, profile, hardware, prompt, "Sent.")
                self.assertIsNotNone(example)
                self.assertEqual(example["labels"][-1], detected_id)
                if reject_sys:
                    rendered = apply_chat_template_compat(
                        tok,
                        [{"role": "system", "content": "Sys"}, {"role": "user", "content": "Hi"}],
                        add_generation_prompt=True,
                    )
                    self.assertIn("Sys\n\nHi", rendered)
