import { test } from "node:test";
import assert from "node:assert/strict";
// The retired rule: the researcher grounds by reading a folder through Drive. Only the
// agent-only Drive route note may describe a Drive read; sentences saying Drive can NOT do it pass.
function retiredRead(sentence) {
  const action = /\b(reads?|lists?|browses?|pulls?|opens?)\b[^.]*\b(through|via|from)\b[^.]*\bDrive\b/i;
  let researcher = false;
  for (const clause of sentence.split(/[;:,]|\b(?:and|but|while|so)\b/i)) {
    const verb = clause.search(action);
    const before = (verb < 0 ? clause : clause.slice(0, verb)).trim();
    // A bare verb after a conjunction shares the preceding subject.
    if (before) researcher = /\b(Gemini|researcher|Deep Research|the run)\b/i.test(before);
    if (researcher && verb >= 0 && !/\b(cannot|not|never|no|nothing|without)\b/i.test(clause)) return true;
  }
  return false;
}

test("a negative in another clause leaves a positive folder read visible", () => {
  assert.ok(retiredRead("The researcher reads the folder through Drive and no upload is needed."));
  assert.ok(retiredRead("No upload is needed, so the researcher opens the folder via Drive."));
  assert.ok(retiredRead("The researcher cannot list files but reads the folder from Drive."));
  assert.equal(retiredRead("The researcher cannot read the folder through Drive."), false);
  assert.equal(retiredRead("The researcher never opens the folder via Drive."), false);
});

test("clause boundaries separate denials and changes of reader", () => {
  for (const clause of ["is not able to read a folder", "does not itself read a folder",
    "never directly opens a folder", "reads no folder", "pulls nothing", "works without a need to read files"])
    assert.equal(retiredRead(`The researcher ${clause} from Drive.`), false, clause);
  for (const join of [";", ":", ",", " and", " but", " while", " so"]) {
    assert.equal(retiredRead(`Deep Research cannot browse folders${join} the owner opens the folder from Drive.`), false);
    assert.ok(retiredRead(`The researcher reads the folder through Drive${join} no upload is needed.`));
  }
});
