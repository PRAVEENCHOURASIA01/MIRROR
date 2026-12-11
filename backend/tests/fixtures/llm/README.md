# LLM response fixtures

Messages API responses in the exact shape the `anthropic` SDK returns. The tests check
them with `anthropic.types.Message.model_validate`. They let the LLM path run in tests
with no API key (architecture §8, Phase 6).

They were **written by hand, not recorded from a live call**: no key was available when
Phase 6 was built. The model name is the placeholder `test-model`. To replace one with a
real recording, save `response.model_dump(mode="json")` from a live call under the same
file name.
