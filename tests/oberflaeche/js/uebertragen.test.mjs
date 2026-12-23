// „Übertragen“ darf nie die falsche Datei beschreiben, auch wenn man während des Lesens oder Schreibens umwählt.
import assert from "node:assert/strict";
import { test } from "node:test";
import { later, page, settle } from "./seite.mjs";

const plan = (mark) => JSON.stringify({ rows: [], hints: [], presets: { datum: [] }, preset_labels: { datum: "Datum" }, mark });

test("die neueste Feldliste gilt, auch wenn eine ältere später ankommt", async () => {
  const answers = { alt: later(), neu: later() };
  const p = page({ transfer_plan: (_s, target) => answers[target].promise });
  await p.T.setFile("source", "quelle");
  p.T.setFile("target", "alt"); await settle();
  p.T.setFile("target", "neu"); await settle();
  answers.neu.done(plan("neu")); await settle();
  answers.alt.done(plan("alt")); await settle();
  assert.equal(p.state.target.path, "neu");
  assert.equal(p.state.plan.mark, "neu");
  assert.equal(p.state.busy, "");
});

test("während des Schreibens bleiben Quelle und Ziel", async () => {
  const p = page({ transfer_plan: async () => plan("x") });
  await p.T.setFile("source", "quelle");
  await p.T.setFile("target", "ziel");
  p.state.writing = true;
  await p.T.setFile("target", "anderes");
  await p.T.setTargets(["b", "c"]);
  await p.T.drop(["d"], null, null);
  assert.equal(p.state.source.path, "quelle");
  assert.equal(p.state.target.path, "ziel");
  assert.equal(p.B._state.viele.files.length, 0);
});

const rows = (paths) => JSON.stringify({ ready: true, errors: {}, rows: paths.map((path) => ({ path, name: path, todo: 1, todo_fs: 0, hints: [] })) });

test("viele Ziele: ein Lauf behält seine Quelle und seine Liste", async () => {
  const used = [], first = later();
  const p = page({ batch_preview: async (_m, paths) => rows(paths),
    batch_apply: async (_m, path, params) => { used.push([path, params.source]); if (path === "z1") await first.promise; return JSON.stringify({ status: "ok", problems: [], notes: [] }); } });
  await p.T.setFile("source", "quelle");
  await p.T.setTargets(["z1", "z2"]); await settle();
  const [go] = p.button("Übertragen");
  go.on.click(); await settle();
  assert.equal(p.B.busy(), true);
  await p.T.setFile("source", "andere");
  await p.T.drop(["z3"], null, null);
  p.B._state.viele.params.source = "andere";
  first.done(); await settle();
  assert.deepEqual(used, [["z1", "quelle"], ["z2", "quelle"]]);
  assert.equal(p.B._state.viele.files.length, 2);
  assert.equal(p.B._state.viele.done, true);
});

test("viele Ziele: Fehler der Vorschau erscheint und verschwindet nach einem erfolgreichen Versuch", async () => {
  let broken = true;
  const p = page({ batch_preview: async (_m, paths) => broken ? JSON.stringify({ error: "OSError: kaputt" }) : rows(paths) });
  await p.T.setFile("source", "quelle");
  await p.T.setTargets(["z1", "z2"]); await settle();
  assert.match(p.root.textContent, /kaputt/);
  broken = false;
  await p.B.refresh("viele");
  assert.doesNotMatch(p.root.textContent, /kaputt/);
});
