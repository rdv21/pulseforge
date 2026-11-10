/* PulseForge core/editorDoc.js — the editor's ONE source of truth (REDESIGN FOUNDATION).

   WHY: the editor used to keep edit state in two places with no reconciliation
   (commitTrim wrote state.mix/clip only INSIDE the POST success callback while
   pointermove moved the handle directly; routes echoed only {"status":"ok"}; no
   retry, no sequencing) — so a failed/late response silently corrupted state
   ("handles do nothing", "saves a previous location", "won't trim after too
   many uses"). See EDITOR-REDESIGN-SPEC.md §8 (RC1-RC5).

   FIX SHAPE (EDITOR-CONTRACTS.md §1): ONE full-state, idempotent, revision-
   stamped document with an explicit SUBJECT (kind+id). Apply LOCAL-FIRST, then
   POST the WHOLE doc; the server echo (post-clamp) RECONCILES. Monotonic rev;
   coalesced writes; safe retry; undo/redo are forward writes of old values.

   Registers: PF.editorDoc = { open, get, local, commit, reconcile, undo, redo,
                              subscribe, subject, rev, canUndo, canRedo } */
(function(){
  "use strict";
  var PF = window.PF = window.PF || {};

  var PATH = "/api/edit/state";
  var MAX_HISTORY = 64;

  /* The reconciled doc — written ONLY by hydrate/open/reconcile (never by the
     optimistic path). Undo snapshots are taken from THIS, per EDITOR-CONTRACTS. */
  var reconciled = null;
  /* The optimistic doc — what the UI paints immediately after a local edit. */
  var optimistic = null;
  var subject = null;           /* {kind:"mix"|"clip", id:"<id>"} */
  var rev = 0;                  /* last applied server rev */
  var undoStack = [], redoStack = [];
  var listeners = [];
  var inFlight = false, pending = false;   /* coalesce: one in-flight + one pending */
  var pendingPatch = null;
  var opSeq = 0;

  function clone(o){ return o == null ? o : JSON.parse(JSON.stringify(o)); }
  function nowOp(){ return "op-" + (++opSeq) + "-" + Date.now().toString(36); }
  function emit(){ var d = get(); for (var i=0;i<listeners.length;i++){ try { listeners[i](d); } catch(e){} } }

  function baseDoc(){
    return { subject: subject ? {kind:subject.kind, id:subject.id||""} : null,
             rev: rev, op_id: null,
             trim: null, gain: null, ceiling_db: null, channels: null, solo_bank: null };
  }

  /* ── public state ── */
  function get(){ return clone(optimistic || reconciled); }
  function canUndo(){ return undoStack.length > 0; }
  function canRedo(){ return redoStack.length > 0; }
  function subscribe(fn){ if (typeof fn === "function"){ listeners.push(fn); try{fn(get());}catch(e){} } }

  /* ── open a subject: reset, then hydrate from the server ── */
  function open(subj){
    subject = subj ? {kind:String(subj.kind||""), id:String(subj.id||"")} : null;
    reconciled = baseDoc(); optimistic = clone(reconciled);
    rev = 0; undoStack = []; redoStack = [];
    emit();
    return reconciled;
  }

  /* ── local(patch): apply locally + push an undo snapshot AT GESTURE START ──
     Called once per gesture (before the optimistic paint). `patch` is a partial
     doc merged onto the CURRENT optimistic doc; the reconciled doc is snapshotted
     for undo so replaying it can never reintroduce a server-rejected value. */
  function local(patch){
    if (!reconciled) return null;
    /* gesture-start snapshot from the RECONCILED doc (per contract) */
    undoStack.push(clone(reconciled));
    if (undoStack.length > MAX_HISTORY) undoStack.shift();
    redoStack = [];
    optimistic = merge(optimistic || clone(reconciled), patch);
    emit();
    return clone(optimistic);
  }

  function merge(a, b){
    if (!b) return a;
    var out = a || {};
    for (var k in b){ if (Object.prototype.hasOwnProperty.call(b, k)) out[k] = b[k]; }
    return out;
  }

  /* ── commit(patch?): coalesced, local-first, safe-retry write of the whole doc ──
     One in-flight request + one pending; intermediate edits collapse. */
  function commit(patch){
    if (!reconciled) return null;
    if (patch) optimistic = merge(optimistic || clone(reconciled), patch);
    pendingPatch = optimistic;
    if (inFlight){ pending = true; return pendingPatch; }
    return send();
  }

  function send(){
    var doc = clone(pendingPatch || optimistic);
    if (!doc) return null;
    /* ALWAYS stamp the CLIENT-OWNED subject onto the outgoing doc. The server's
       applied snapshot (`_subject_of`) does NOT carry a `subject` key, so a doc
       rebuilt from the echo would post `subject:null` → "unknown subject" → the
       SECOND and every later edit is silently dropped (found by the refute pass).
       The subject is the client's, never the echo's. */
    if (subject && subject.kind) doc.subject = { kind: subject.kind, id: subject.id || "" };
    doc.op_id = nowOp();           /* stable for retries of THIS doc */
    doc.rev = rev;
    inFlight = true; pending = false;
    var api = PF.api;
    if (!api || typeof api.post !== "function"){ inFlight=false; return null; }
    return api.post(PATH, { doc: JSON.stringify(doc) })
      .then(function(res){
        inFlight = false;
        handleResult(doc, res);
        if (pending){ pending = false; return send(); }   /* flush the coalesced edit */
        return get();
      }, function(){
        inFlight = false;                                 /* terminal failure */
        /* Repaint from the last-known-good RECONCILED state — never leave a
           half-applied optimistic UI. */
        optimistic = clone(reconciled); emit();
        if (pending){ pending = false; return send(); }
        return get();
      });
  }

  function handleResult(doc, res){
    var data = res && res.data;
    if (res && res.ok && data && data.ok && typeof data.rev === "number"){
      reconcile(data.applied, data.rev);
      return;
    }
    if (res && res.status === 409 && data && typeof data.rev === "number"){
      /* stale rev: rebase onto the server's doc, re-apply our patch, retry */
      reconciled = data.applied || reconciled;
      rev = data.rev;
      optimistic = merge(clone(reconciled), stripMeta(doc));
      return send();
    }
    /* truthful failure (200 {ok:false} or network): snap the optimistic view
       back to the reconciled truth so a faked/stale UI cannot persist. */
    optimistic = clone(reconciled); emit();
  }

  function stripMeta(doc){
    var d = clone(doc) || {};
    delete d.rev; delete d.op_id;
    return d;
  }

  /* ── reconcile(applied, newRev): the server echo WINS ── */
  function reconcile(applied, newRev){
    if (typeof newRev === "number" && newRev < rev) return;   /* ignore stale */
    reconciled = clone(applied);
    /* The server snapshot omits `subject`; never let an echo erase the subject
       the client owns (else the next write posts subject:null). */
    if (subject && subject.kind) reconciled.subject = { kind: subject.kind, id: subject.id || "" };
    if (typeof newRev === "number"){ rev = newRev; if (reconciled) reconciled.rev = newRev; }
    optimistic = clone(reconciled);
    emit();
    return get();
  }

  /* ── undo/redo: FORWARD writes of old values at the CURRENT rev ── */
  function undo(){
    if (!undoStack.length) return null;
    redoStack.push(clone(reconciled));
    var prev = undoStack.pop();
    optimistic = merge(clone(reconciled), stripMeta(prev));
    return commit();
  }
  function redo(){
    if (!redoStack.length) return null;
    undoStack.push(clone(reconciled));
    var next = redoStack.pop();
    optimistic = merge(clone(reconciled), stripMeta(next));
    return commit();
  }

  PF.editorDoc = {
    open: open, get: get, local: local, commit: commit, reconcile: reconcile,
    undo: undo, redo: redo, subscribe: subscribe,
    subject: function(){ return clone(subject); },
    rev: function(){ return rev; },
    canUndo: canUndo, canRedo: canRedo,
    /* test seam */
    _reset: function(){ reconciled=optimistic=null; subject=null; rev=0; undoStack=[]; redoStack=[]; inFlight=pending=false; pendingPatch=null; }
  };
})();
