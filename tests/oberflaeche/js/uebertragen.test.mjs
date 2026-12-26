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

test("Sicherung: umschalten vor dem Start; ein laufender Vorgang behält, was beim Start galt", async () => {
  const used = [], first = later();
  const p = page({ batch_add: async (paths) => ({ files: paths.map((path) => ({ path, name: path, size: 5 })), skipped: 0, backups: 0 }),
    batch_preview: async (_m, paths) => rows(paths),
    batch_apply: async (_m, path, params) => { used.push([path, params.backup]); if (path === "z1") await first.promise;
      return JSON.stringify({ status: "ok", problems: [], notes: [], backup: params.backup ? `C:\\x\\${path}_remmeta-backup.jpg` : "" }); } });
  await p.T.setFile("source", "quelle");
  await p.T.setTargets(["z1", "z2"]); await settle();
  assert.match(p.root.textContent, /Es wird keine Sicherung angelegt/);
  p.button("Sicherung einschalten")[0].on.click(); await settle();
  assert.match(p.root.textContent, /neben jeder Datei eine Sicherung an \(zusammen 10\)/);
  p.button("Übertragen")[0].on.click(); await settle();
  p.settings.backup = "off";
  first.done(); await settle();
  assert.deepEqual(used, [["z1", true], ["z2", true]]);
  assert.match(p.root.textContent, /2 Sicherungen liegen neben den Dateien/);
  assert.equal(p.button("Sicherung im Ordner zeigen").length, 1);
});

test("Sicherung: ein Ziel", async () => {
  const sent = [];
  const plan1 = JSON.stringify({ rows: [{ key: "a", label: "A", group: "a", available: true, writable: true, actions: [] }], hints: [],
    presets: { datum: ["a"] }, preset_labels: { datum: "Datum" } });
  const p = page({ transfer_plan: async () => plan1, transfer_apply: async (sel) => { sent.push(sel.backup);
    return JSON.stringify({ rows: [], hints: [], result: { exit: 0, message: "Fertig", backup: sel.backup ? "/x/b_remmeta-backup.jpg" : "" } }); } });
  for (const [backup, note] of [["on", /Eine Sicherung liegt neben der Datei: b_remmeta-backup\.jpg/], ["off", /einzige Aufzeichnung/]]) {
    p.settings.backup = backup;
    await p.T.setFile("source", "quelle");
    await p.T.setFile("target", "ziel"); await settle();
    p.button("Übertragen")[0].on.click(); await settle();
    assert.match(p.root.textContent, note);
  }
  assert.deepEqual(sent, [true, false]);
});

test("Fortschritt: läuft beim Schreiben mit und endet auch nach einem Fehler", async () => {
  const answer = later();
  const p = page({ transfer_plan: async () => plan("x"), transfer_apply: () => answer.promise });
  await p.T.setFile("source", "quelle");
  await p.T.setFile("target", "ziel"); await settle();
  p.state.plan.rows = [{ key: "a", label: "A", selected: true, usable: true, actions: [] }];
  p.T.show();
  const [go] = p.button("Übertragen");
  go.on.click(); await settle();
  assert.deepEqual(p.actions, [["fortschritt", "uebertragen"]]);
  assert.equal(p.root.all().filter((n) => n.attrs["data-progress"] === "uebertragen").length, 1);
  answer.done("kein JSON"); await settle();
  assert.deepEqual(p.actions.slice(0, 2), [["fortschritt", "uebertragen"], ["fortschritt aus", "uebertragen"]]);
});
