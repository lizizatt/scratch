import assert from "node:assert/strict";
import { test } from "node:test";
import { microphoneErrorMessage } from "./microphone.mjs";

test("microphone errors explain how to recover or try the demo", () => {
  const cases = [
    ["NotAllowedError", /site settings/],
    ["NotFoundError", /No microphone found.*Connect/],
    ["NotReadableError", /close other apps/],
    ["AbortError", /Check your device/],
  ];
  for (const [name, recovery] of cases) {
    const message = microphoneErrorMessage(name);
    assert.match(message, recovery);
    assert.match(message, /try again/i);
    assert.match(message, /try the demo/i);
  }
});
