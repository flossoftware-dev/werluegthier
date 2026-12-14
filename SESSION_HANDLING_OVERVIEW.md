# Werluegthier - Session Handling Overview

Realtime gameshow: one Flask process serves the pages **and** the Socket.IO layer, so a
browser can open a WebSocket to the same origin. A session master controls the stage for
every connected participant.

Run the functional checks with:

    venv\Scripts\python.exe test_session_handling.py

## Architecture

* `app.py` - Flask routes, shared session state, Socket.IO handlers.
* `templates/socket_client.js` - one shared browser client, inlined by every template
  with `{% include 'socket_client.js' %}`. A page supplies its configuration through
  `window.werluegthier` (`username`, `user_id`, `ready`, `controls`), because that is
  only known server side.
* `static/css/` - `styles.css` (shared), `admin-panel.css` (master),
  `user-dashboard.css` (players).
* `static/backgrounds/` - standalone stage mock-ups (`stage1`, `stage2`, `game-over`).
* `clientside_templates/` - an unused TypeScript scratch client; the real client is
  `templates/socket_client.js`. Its `node_modules/` is git-ignored.

## Server state (all in `app.py`)

| Name | Meaning |
|------|---------|
| `connected_users` | `username -> user_id` |
| `sid_to_username` | `sid -> (user_id, username)` - the socket identity map |
| `ready_users` | set of usernames that are ready (key present == ready) |
| `credits` | `username -> game credits`; every session starts at 0 |
| `turn_order` / `turn_index` | play order (admin excluded) and the index of the participant whose turn it is |
| `verdicts` | `username -> 'ok' or 'peek'`, judgments of the non-turn participants |
| `answers` | `username -> answer text` of the participant whose turn it is |
| `peeked_users` | set of turnusers that looked up the solution this round |
| `answer_correct` | the master's factual verdict on the answer: `True`, `False` or `None` (unset) |
| `answer_checked` | `False` until the session master pressed "Prüfen" (`check_answer`) for the current question; a new question and the turn pass reset it again |
| `current_background` | `{'background': 'color' or 'class', 'value': ...}` |
| `current_question` | the question currently on the stage |
| `vote_counts` | `option -> votes` for the current question |
| `change_times` | `sid -> [timestamps]`, used for the background rate limit |

## Events

Server to client: `update_users`, `update_background`, `update_question`,
`update_votes`, `update_ready`, `update_credits`, `update_turn`,
`update_verdicts`, `update_answer_verdict`, `round_scored`, `redirect_event`,
plus the master-only `session_not_ready`, `next_turn_rejected`,
`receive_answer`, `peek_alert` and `rate_limited`; the private
`peek_result` goes to the peeking turnuser only and the private
`solution_reveal` (the Prüfen reveal) only to the requesting master socket.

Client to server: `current_background` (ask for the stage), `change_background`,
`question`, `vote`, `set_ready`, `start_sessions`, `submit_answer`,
`peek_answer`, `set_verdict`, `check_answer`, `set_answer_verdict`, `next_turn`.

## Round-based game

On `start_sessions` the turn order is set (non-admin participants, join order),
`turn_index` starts at 0, credits reset to 0 and the old A/B/C/D voting is
replaced by the round mechanics:

* The rectangle of the participant whose turn it is is highlighted yellow
  (`.arena-turn`); there is no separate text headline for the turn.
* `question` is broadcast to **every** client (`broadcast=True`) and replaces
  their headline; a newcomer mid-round receives the current question on connect.
* The player up sees a text input (`#answer-input`) and sends the answer with
  `submit_answer`; it is broadcast (`receive_answer`) and shown in the verdict
  slot (`.arena-verdict`) of the answering participant's arena rectangle -
  max `ANSWER_MAX_LEN` (500) characters. The master's question panel keeps a
  copy in its answer log (`#answer-log`).
* Everybody else sees two judgment buttons (`#verdict-ok-btn`,
  `#verdict-peek-btn`); `set_verdict` accepts only `'ok'` and `'peek'` and the
  player whose turn it is may not judge themself. Verdicts are broadcast with
  `update_verdicts` and shown below each participant's credits, colouring the
  tile border green (`arena-verdict-ok`) or red (`arena-verdict-peek`).
* The player up may look up the solution of the current question
  (`peek_answer`); the answer and its trivia come back privately as
  `peek_result`. The session master receives a `peek_alert` (username +
  question) and sees it in the answer log of the question panel.
* Before judging, the master checks the answer with the "Prüfen" button
  (`#check-answer-btn`, `check_answer`): the stored solution of the current
  question from the question bank comes back privately as `solution_reveal`
  - emitted without `broadcast`, so only the requesting master socket sees
  it, never a participant - and sets `answer_checked`. The Richtig/Falsch
  selector (`#answer-verdict-controls`) stays hidden until the check, and
  `set_answer_verdict` is rejected while `answer_checked` is falsy, so the
  master always compares the answer against the stored solution first.
  A new question closes the check again; `answer_checked` is also reset on
  session start/reset and when the turn passes.
* `next_turn` is session master only; it scores the finished round (see below),
  moves the turn on and clears `verdicts`, `answers`, `peeked_users` and
  `answer_correct`. It is gated: the turn passes only when the turnuser
  answered, every other connected participant placed a judgment **and** the
  master set the Korrekt/Falsch verdict, otherwise the master receives
  `next_turn_rejected` naming what is missing. The master's button
  (`#next-turn-btn`) starts disabled and the client enables it only for a
  complete round (`.btn:disabled` in `styles.css`); a tab that reloads
  mid-round receives the running answer and the verdict on connect, so the
  gate survives the refresh. A reloaded master tab additionally gets the
  private `solution_reveal` replayed (when it is the master, the answer was
  checked and a question is on the stage), so the unlocked Richtig/Falsch
  selector reappears without checking again.

## Scoring

The master judges the answer factually with `#answer-correct-btn` /
`#answer-wrong-btn` ("Richtig" / "Falsch"), which emit `set_answer_verdict`
(only the master, only a strict boolean is accepted, and only after the
master pressed "Prüfen" - see `answer_checked` above; everybody sees the
verdict through `update_answer_verdict` and the status row
`#answer-verdict-status`). When `next_turn` finally passes, `score_round()`
awards the credits once with a fixed four-rule formula and broadcasts
`update_credits` followed by `round_scored` (the client writes the summary
into the answer log as a `.round-scored-line`):

* `J` is the number of judges - all connected players minus the turnuser,
  the session master being the referee and not a judge.
* **Case A**, the answer was judged wrong: the turnuser loses `20 * J`
  credits (may go negative), every judge gains `+20`. The peek judgments
  are not weighed, `k` stays 0.
* **Case B**, the answer was judged correct: the turnuser's base points are
  `40` when they peeked at the solution and `100` otherwise. `k` counts the
  judges whose judgment does not match the real peek state; the turnuser
  gains `base_points + 30 * k`. Every judge who saw through the real peek
  state (their `'ok'`/`'peek'` judgment matches) gains `+40`, a fooled judge
  gains nothing.

Covered by `test_round_based_game_flow`,
`test_next_turn_is_gated_on_a_complete_round`,
`test_answer_verdict_is_master_only` (including the Prüfen gate and the
reconnect replay of the verdict and the private solution reveal),
`test_scoring_case_a_wrong_answer` and
`test_scoring_case_b_correct_with_real_peek`.

## Ready / unready

`ready_users` is a **set**: a username is in it exactly when that participant is ready.
`set_ready` therefore adds the key when ready and **removes** it when not. Storing
`False` instead would keep the name in the broadcast `list(ready_users)` and leave the
participant green with a stuck button - that was a real bug, now covered by
`test_unready_removes_the_participant_from_the_ready_list`.

* The ready button lives on `loggedin.html` (`#make-ready-btn`); the count is on the
  two master pages (`#ready-count`).
* `start_sessions` is gated: it only moves clients when every connected non-admin
  participant is ready, otherwise the master receives `session_not_ready`.
* Readiness is cleared when a participant's **last** socket disconnects.
* `connected_users` is keyed by username, but a username can have several live
  sockets. Starting a session redirects every client to another page, so the new
  socket is registered before the old one reports its disconnect. The disconnect
  handler therefore only removes the participant when no other socket carries the
  same username - otherwise the stale disconnect deletes the entry of the socket
  that is still alive and every redirected client vanishes from the arena. This is
  covered by `test_participant_survives_a_page_redirect`.
* The client repaints the ready marks after rebuilding the user list, so a later
  `update_users` cannot wipe the green names.

## Stage and backgrounds

`change_background` accepts only whitelisted payloads (`HEX_COLOR_RE`, `RGB_COLOR_RE`,
`CSS_CLASS_RE`); anything else falls back to `#2c3e50`, so no markup can be injected
into a client page. The current stage is replayed to clients that connect or reload.

## Identity and tabs

A browser keeps **one** session cookie, so all of its tabs share it. Every login
overwrites `session['username']`, which used to make `identity_matches()` pass for
the most recent login only - starting a session therefore bounced every tab except
the newest one back to the login page.

The browser now remembers all of its identities in `session['identities']`, and each
identity keeps its own `user_id`. Every tab keeps its own identity and reaches its own
pages, while a browser that never logged in as that user is still sent to the login
form. Covered by `test_one_browser_can_run_several_tabs`.

Note that `identity_matches()` still accepts an anonymous browser (no session at all),
which is pre-existing behaviour and worth tightening.

## Guards

`MAX_USERS` (20), a background rate limit (5 per 10 s per sid), a 30-minute
inactivity logout, `USERNAME_RE` on login, same-origin-only `redirect_event` handling,
and `Cache-Control: no-store` on every response.

## Known gaps

* Readiness is keyed by username, so two tabs under the same name share one flag.
* `set_ready` has no rate limit or payload whitelist (unlike `change_background`).
* `usersession.html` has no ready button - readiness is a pre-start gate.
* If the turnuser disconnects before answering, the round can never be
  completed and `next_turn` keeps rejecting - there is no skip yet.
* `clientside_templates/client.ts` hardcodes a username and is wired to nothing.
* `app.py.bak` and `templates/sessionmaster.html.bak` are stale pre-rewrite copies
  (git-ignored); the real history is in git.

## Quick reference

| File | Purpose |
|------|---------|
| `app.py` | Flask backend, state, Socket.IO handlers |
| `test_session_handling.py` | 24 functional checks, no browser or server needed |
| `templates/index.html` | login |
| `templates/loggedin.html` | player dashboard + ready button |
| `templates/sessionmaster.html` | master control panel |
| `templates/adminsession.html` | master stage view |
| `templates/usersession.html` | player stage view |