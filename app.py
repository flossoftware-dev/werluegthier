from flask import Flask, render_template, request, redirect, url_for, session
from flask_socketio import SocketIO, emit, disconnect
import json
import uuid
import re
import logging
import time
import os

# ---------------------------------------------------------------------------
# Logging + deployment configuration
# ---------------------------------------------------------------------------
# INFO-level logs for connects/disconnects; the format is
# kept compact so the dev console stays readable. For a real deployment run
# the app behind waitress/gunicorn/hypercorn instead of the Werkzeug server.
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('werluegthier')


def load_questions(path=None):
    """Load the question bank from the JSON file next to this module.

    Each entry of the file is a one-key object::

        {"<question text>": ["<correct answer>", "hint1 | hint2 | hint3"]}

    It is parsed into ``{'question': ..., 'answer': ..., 'hints': [...]}``
    dicts for the session master's question selector. A missing or broken
    file simply yields an empty list - the app keeps running.
    """
    if path is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'gemini-code-1797020819651.json')
    try:
        with open(path, encoding='utf-8') as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        logger.warning('question file not loaded (%s): %s' % (path, exc))
        return []
    questions = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        for text, data in entry.items():
            data = data if isinstance(data, list) else []
            answer = data[0] if data and isinstance(data[0], str) else ''
            hints = [h.strip() for h in data[1].split('|')] \
                if len(data) > 1 and isinstance(data[1], str) else []
            questions.append({'question': text,
                              'answer': answer,
                              'hints': hints})
    logger.info('%d questions loaded from %s' % (len(questions), path))
    return questions


QUESTIONS = load_questions()  # question bank for the master's selector


def load_secret_key():
    """Secret key from SESSION_SECRET_KEY env var or a .env file; fallback
    'development' keeps local runs working without any config at all."""
    key = os.environ.get('SESSION_SECRET_KEY')
    if not key:
        env_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), '.env')
        if os.path.exists(env_path):
            with open(env_path, encoding='utf-8') as fh:
                for line in fh:
                    line = line.strip()
                    if '=' in line:
                        name, value = line.split('=', 1)
                        if name.strip() == 'SESSION_SECRET_KEY':
                            key = value.strip()
    return key or 'development'


app = Flask(__name__, template_folder='templates')
# Secret key from .env / SESSION_SECRET_KEY, else 'development'.
app.secret_key = load_secret_key()
socketio = SocketIO(app)

connected_users = {}  # username: user_id
sid_to_username = {}  # sid: (user_id, username)
vote_counts = {}      # option: number of votes cast for the current question
current_question = ''  # the question currently on the stage
ready_users = {}     # set of usernames that are ready (key present == ready)
credits = {}         # username: game credits; every session starts at 0
turn_order = []      # usernames in play order (session master excluded)
turn_index = 0       # index into turn_order of the current player
verdicts = {}        # 'ok' | 'peek' - judgment of a non-turn player
answers = {}         # username: answer text of the current player
peeked_users = set()   # turnusers that looked up the solution this round
answer_correct = None  # master's factual verdict on the answer: True | False | None
answer_checked = False  # master pressed "Prüfen": the correct answer of the
                        # current question was revealed to the master, which
                        # unlocks the Richtig/Falsch selector
# The current session master's name. 'admin' is the default; the login
# page's master button replaces it with whatever name was typed in.
SESSION_MASTER = 'admin'

# Only this value shape is ever accepted, so no markup can be pushed
# into a client page.
USERNAME_RE = re.compile(r'^[A-Za-z0-9_.-]{1,32}$')

# ---------------------------------------------------------------------------
# Limits and guards (error handling / security / deployment)
# ---------------------------------------------------------------------------
MAX_USERS = 20               # max concurrent participants (admin included)
SESSION_TIMEOUT_SECONDS = 1800  # auto-logout after 30 min of inactivity
QUESTION_MAX_LEN = 200       # max length of a broadcast question
VOTE_OPTIONS = ('A', 'B', 'C', 'D')  # the only vote options accepted
ANSWER_MAX_LEN = 500  # max length of an answer from the current player
VERDICT_OPTIONS = ('ok', 'peek')  # judgments accepted from other players


def sanitize_question(event):
    """Return safe question text for a question payload."""
    if not isinstance(event, dict):
        return None
    text = event.get('question', '')
    if not isinstance(text, str) or len(text) > QUESTION_MAX_LEN:
        return None
    return text.strip()


def sanitize_vote(option):
    """Only the four preset vote options are accepted."""
    if isinstance(option, str) and option in VOTE_OPTIONS:
        return option
    return None


def is_admin(sid):
    """True if this socket belongs to the session master's identity."""
    info = sid_to_username.get(sid)
    return info is not None and info[1] == SESSION_MASTER


def current_turn():
    """The username of the participant whose turn it is, None if no session."""
    if not turn_order:
        return None
    return turn_order[turn_index % len(turn_order)]


def missing_round_actions():
    """Usernames whose action is still missing to complete the round: the
    turnuser has to answer, every other participant has to judge."""
    turn = current_turn()
    missing = []
    if turn and not answers.get(turn):
        missing.append(turn)
    for name in connected_users:
        if name != SESSION_MASTER and name != turn \
                and not verdicts.get(name):
            missing.append(name)
    return missing


def round_is_complete():
    """True if the round may be passed: the turnuser answered, every other
    connected participant placed a judgment and the master judged the answer
    as factually correct or wrong."""
    if not current_turn():
        return False
    if answer_correct is None:
        return False
    return not missing_round_actions()


def sid_of(username):
    """The sid of the first socket of this participant, None if offline."""
    for sid, info in list(sid_to_username.items()):
        if info[1] == username:
            return sid
    return None


def solution_of(question):
    """The stored solution of a question, '' when the bank has no entry."""
    for entry in QUESTIONS:
        if entry['question'] == question:
            return entry.get('answer', '')
    return ''


def ensure_identity(username):
    """Give this browser a user_id so the template can hand it to Socket.IO.

    Every identity this browser has logged in with keeps its own user_id, so
    several tabs of one browser can hold on to their own identity even though
    they share a single session cookie.
    """
    identities = session.setdefault('identities', {})
    if username not in identities:
        identities[username] = str(uuid.uuid4())
    session['username'] = username
    session['user_id'] = identities[username]
    session['last_active'] = time.time()
    connected_users[username] = session['user_id']


def identity_matches(username):
    """A page may be rendered for an identity this browser logged in as.

    Tabs of one browser share the same session cookie, so the check cannot rely
    on ``session['username']`` alone: that key only remembers the identity of
    the most recent login, and every other tab would be bounced to the login
    page. The browser therefore remembers all of its identities.
    """
    known = session.get('identities') or {}
    return username in known or session.get('username') in (None, username)


@app.before_request
def enforce_session_timeout():
    """Auto-logout a browser that has been inactive for too long."""
    username = session.get('username')
    if username:
        last_active = session.get('last_active')
        if last_active and time.time() - last_active > SESSION_TIMEOUT_SECONDS:
            logger.info('session timeout for %s - logging out' % username)
            session.clear()
            return redirect(url_for('do_login'))
        session['last_active'] = time.time()


@app.route('/', methods=['GET', 'POST'])
def do_login():
    global SESSION_MASTER
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        if not username:
            return render_template('index.html', error="Username required")
        if not USERNAME_RE.match(username):
            return render_template(
                'index.html',
                error="Only letters, numbers, '_', '.' and '-' "
                      "(max. 32) are allowed")
        if len(connected_users) >= MAX_USERS:
            return render_template(
                'index.html',
                error="Session is full - max %d concurrent users" % MAX_USERS)
        if request.form.get('as_master'):
            # The master button uses the name typed into the input box as
            # the session master's identity from now on.
            SESSION_MASTER = username
            logger.info('%s is the session master' % username)
        session['username'] = username
        session['user_id'] = str(uuid.uuid4())  # Unique per browser session
        session['last_active'] = time.time()
        # Remember this identity for the browser, so tabs that logged in with
        # another username before stay reachable (they share one cookie).
        session.setdefault('identities', {})[username] = session['user_id']
        connected_users[username] = session['user_id']
        logger.info('%s logged in' % username)
        if username == SESSION_MASTER:
            return redirect(url_for('display_adminpanel', username=username))
        else:
            return redirect(url_for('display_userpanel', username=username))
    return render_template('index.html')


@app.route('/loggedin/<username>')
def display_userpanel(username):
    """User dashboard shown right after login."""
    if not username or username == SESSION_MASTER \
            or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('loggedin.html',
                           username=username,
                           users=list(connected_users.keys()),
                           ready=ready_users.get(username, False))


@app.route('/sessionmaster/<username>')
def display_adminpanel(username):
    """Session master control panel: connected clients + session control."""
    if username != SESSION_MASTER or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('sessionmaster.html',
                           username=username,
                           display_name='Sessionmaster',
                           users=list(connected_users.keys()),
                           questions=QUESTIONS)


@app.route('/adminsession')
def display_adminsession():
    """Session master stage view, used after a session has been started."""
    # identity_matches() instead of session['username']: another tab of this
    # browser may have logged in since, and the master still has to reach it.
    if not identity_matches(SESSION_MASTER):
        return redirect(url_for('do_login'))
    ensure_identity(SESSION_MASTER)
    return render_template('adminsession.html',
                           username=SESSION_MASTER,
                           display_name='Sessionmaster',
                           users=list(connected_users.keys()),
                           questions=QUESTIONS)


@app.route('/sessionstarted/<username>')
def display_session_started(username):
    """Example page shown to a participant once the session has started."""
    if not username or username == SESSION_MASTER \
            or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('sessionstarted.html',
                           username=username,
                           users=list(connected_users.keys()),
                           turnuser=current_turn())


@app.route('/usersession/<username>')
def display_usersession(username):
    """Stage view of one participant after the session has started."""
    if not username or username == SESSION_MASTER \
            or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('usersession.html',
                           username=username,
                           users=list(connected_users.keys()))


@app.after_request
def add_header(r):
    """Never serve a cached template render while developing."""
    r.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    r.headers["Pragma"] = "no-cache"
    r.headers["Expires"] = "0"
    return r


@app.context_processor
def inject_session_master():
    """The arena is shared JS: it needs to know who the master is."""
    return {'session_master': SESSION_MASTER}


# ---------------------------------------------------------------------------
# Realtime (Socket.IO) layer
# ---------------------------------------------------------------------------
@socketio.on('start_sessions')
def start_sessions_windows():
    """Start a session: only when every non-admin participant is ready."""
    global turn_order, turn_index, current_question, answer_correct
    global answer_checked
    if not is_admin(request.sid):
        who = sid_to_username.get(request.sid)
        logger.warning('start_sessions rejected: %s is not the session master'
                       % (who[1] if who else request.sid))
        return  # only the master may move all clients into the session
    # The session master does not have to be ready - only the players do.
    not_ready = [username for sid, (user_id, username)
                 in list(sid_to_username.items())
                 if username != SESSION_MASTER
                 and not ready_users.get(username)]
    if not_ready:
        emit('session_not_ready',
             {'message': 'Not ready yet: %s' % ', '.join(not_ready)},
             to=request.sid)
        logger.warning('session start rejected: %s are not ready'
                       % ', '.join(not_ready))
        return
    # Every session starts with a clean score board.
    for username in list(connected_users):
        credits[username] = 0
    emit('update_credits', {'credits': dict(credits)}, broadcast=True)
    # Round-based game: the first non-admin participant is up first, and the
    # round starts without question, without answers and without judgments.
    turn_order = [name for name in connected_users if name != SESSION_MASTER]
    turn_index = 0
    verdicts.clear()
    answers.clear()
    peeked_users.clear()
    answer_correct = None
    answer_checked = False
    current_question = ''
    emit('update_turn', {'turn': current_turn()}, broadcast=True)
    emit('update_verdicts', {'verdicts': {}}, broadcast=True)
    emit('update_answer_verdict', {'correct': None}, broadcast=True)
    for sid, (user_id, username) in list(sid_to_username.items()):
        if username == SESSION_MASTER:
            url = url_for('display_adminsession')
        else:
            # Everyone else lands on the "session has started" page.
            url = url_for('display_session_started', username=username)
        emit('redirect_event', url, to=sid)
    logger.info('session started for %d clients' % len(sid_to_username))


@socketio.on('set_ready')
def handle_set_ready(event):
    """Toggle a participant's own readiness and broadcast the ready list."""
    info = sid_to_username.get(request.sid)
    if not info:
        return  # a client without an identity may not change the ready list
    username = info[1]
    ready = event.get('ready', False) if isinstance(event, dict) else False
    if ready:
        ready_users[username] = True
    else:
        # The entry has to be removed, not set to False: the broadcast sends
        # list(ready_users), i.e. the keys, so a kept key would keep the
        # participant in the ready list (name stays green, button stuck).
        ready_users.pop(username, None)
    emit('update_ready', {'ready': list(ready_users)}, broadcast=True)
    state = 'ready' if username in ready_users else 'not ready'
    logger.info('%s is %s' % (username, state))


@socketio.on('connect')
def handle_connect(auth=None):
    user_id = (auth or {}).get('user_id')
    username = (auth or {}).get('username')
    if user_id and username:
        if len(connected_users) >= MAX_USERS:
            logger.warning('connection rejected: session is full (%d/%d)'
                           % (len(connected_users), MAX_USERS))
            disconnect()
            return
        sid_to_username[request.sid] = (user_id, username)
        connected_users[username] = user_id
        logger.info('%s connected' % username)
        # IMPORTANT: Broadcast the updated user list to ALL clients including
        # the one that just connected.
        emit('update_users', list(connected_users.keys()), broadcast=True)
        # A newcomer mid-round sees the question that is on the stage.
        if current_question:
            emit('update_question', {'question': current_question})
        # Bring the newcomer up to the running round.
        emit('update_turn', {'turn': current_turn()})
        emit('update_verdicts', {'verdicts': dict(verdicts)})
        # The running answer is replayed as well, so a tab that was reloaded
        # mid-round can rebuild the next-turn gate after the refresh.
        turn = current_turn()
        if turn and answers.get(turn):
            emit('receive_answer', {'username': turn, 'answer': answers[turn]})
        # The master's factual verdict is replayed too, so a reloaded master
        # tab keeps the next-turn gate open without judging the answer twice.
        emit('update_answer_verdict', {'correct': answer_correct})
        # The master's private solution reveal ("Prüfen") is replayed as
        # well, so a reloaded master tab sees the correct answer again and
        # the already unlocked Richtig/Falsch selector reappears.
        if is_admin(request.sid) and answer_checked and current_question:
            emit('solution_reveal',
                 {'question': current_question,
                  'answer': solution_of(current_question)})
        # Bring the newcomer up to the readiness the others already see.
        emit('update_ready', {'ready': list(ready_users)}, broadcast=True)
        # ...and up to the score board of the running session.
        credits.setdefault(username, 0)
        emit('update_credits', {'credits': dict(credits)}, broadcast=True)


@socketio.on('question')
def broadcast_question(event):
    """Broadcast the current question to every client (session master only)."""
    if not is_admin(request.sid):
        who = sid_to_username.get(request.sid)
        logger.warning('question rejected: %s is not the session master'
                       % (who[1] if who else request.sid))
        return
    text = sanitize_question(event)
    if text is None:
        return  # unexpected payloads are dropped, not forwarded
    global current_question, answer_correct
    global answer_checked
    current_question = text
    # Every client receives the question; on their page it replaces
    # the headline.
    emit('update_question', {'question': text}, broadcast=True)
    # A new question means a new answer; the judgments of the round stay
    # until the master passes the turn.
    answers.clear()
    # The peek state and the factual verdict belong to the finished round.
    peeked_users.clear()
    answer_correct = None
    answer_checked = False
    emit('update_answer_verdict', {'correct': None}, broadcast=True)
    # Reset the vote tally for the new question.
    vote_counts.clear()
    emit('update_votes', {'tally': {}}, broadcast=True)
    logger.info('question to %s: %s' % (current_turn(), text))


@socketio.on('vote')
def handle_vote(event):
    """Count a vote for one of the preset options and broadcast the tally."""
    option = event.get('option', '') if isinstance(event, dict) else ''
    option = sanitize_vote(option)
    if option is None:
        return  # only A/B/C/D are accepted
    vote_counts[option] = vote_counts.get(option, 0) + 1
    emit('update_votes', {'tally': dict(vote_counts)}, broadcast=True)
    logger.info('vote %s received' % option)


@socketio.on('submit_answer')
def handle_submit_answer(event):
    """The participant whose turn it is answers; everybody sees it."""
    info = sid_to_username.get(request.sid)
    if not info:
        return
    username = info[1]
    if username != current_turn():
        return  # only the participant whose turn it is may answer
    text = event.get('answer', '') if isinstance(event, dict) else ''
    if not isinstance(text, str):
        return
    text = text.strip()[:ANSWER_MAX_LEN]
    if not text:
        return
    answers[username] = text
    emit('receive_answer', {'username': username, 'answer': text},
         broadcast=True)
    logger.info('answer of %s received' % username)


@socketio.on('peek_answer')
def handle_peek_answer(event):
    """The participant whose turn it is looks up the solution of the question.

    The correct answer and its trivia come from the question bank and are
    sent to the peeking client only, so nobody else sees them. The session
    master is informed about the peek so they can weigh it when judging.
    """
    info = sid_to_username.get(request.sid)
    if not info:
        return
    username = info[1]
    if username != current_turn():
        return  # only the participant whose turn it is may peek
    if not current_question:
        return  # nothing is on the stage yet
    for entry in QUESTIONS:
        if entry['question'] == current_question:
            emit('peek_result',
                 {'question': current_question,
                  'answer': entry.get('answer', ''),
                  'hints': list(entry.get('hints', []))})
            # The scoring needs to know that this turnuser peeked.
            peeked_users.add(username)
            master_sid = sid_of(SESSION_MASTER)
            if master_sid:
                emit('peek_alert',
                     {'username': username,
                      'question': current_question},
                     to=master_sid)
            logger.info('%s peeked at the solution' % username)
            return
    logger.warning('peek without a bank entry for: %s' % current_question)


@socketio.on('set_verdict')
def handle_set_verdict(event):
    """A participant who is not up judges the answer of the current player."""
    info = sid_to_username.get(request.sid)
    if not info:
        return
    username = info[1]
    verdict = event.get('verdict', '') if isinstance(event, dict) else ''
    if verdict not in VERDICT_OPTIONS:
        return  # only 'ok' and 'peek' are accepted
    if username == current_turn():
        return  # the player whose turn it is does not judge themself
    verdicts[username] = verdict
    emit('update_verdicts', {'verdicts': dict(verdicts)}, broadcast=True)
    logger.info('%s judged %s: %s' % (username, current_turn(), verdict))


@socketio.on('check_answer')
def handle_check_answer(event):
    """Session master only: reveal the correct answer of the current question.

    The master clicks "Prüfen" before judging the round: the stored solution
    from the question bank comes back privately (``solution_reveal``), so no
    participant ever sees it, and only then is the Richtig/Falsch selector
    unlocked on the master's page.
    """
    global answer_checked
    if not is_admin(request.sid):
        who = sid_to_username.get(request.sid)
        logger.warning('check_answer rejected: %s is not the session master'
                       % (who[1] if who else request.sid))
        return
    if not current_question:
        return  # nothing is on the stage yet
    answer_checked = True
    # emit() without 'broadcast' reaches the requesting master only.
    emit('solution_reveal',
         {'question': current_question,
          'answer': solution_of(current_question)})
    logger.info('%s checked the answer of the round (turn: %s)'
                % (SESSION_MASTER, current_turn()))


@socketio.on('set_answer_verdict')
def handle_set_answer_verdict(event):
    """Session master only: judge whether the current answer is factually
    correct or wrong - the scoring of the round depends on this verdict.

    The verdict is only accepted after the master pressed "Prüfen"
    (``check_answer``), so the master always compares the answer against the
    stored solution before judging.
    """
    global answer_correct
    if not is_admin(request.sid):
        who = sid_to_username.get(request.sid)
        logger.warning('answer verdict rejected: %s is not the session master'
                       % (who[1] if who else request.sid))
        return
    if not answer_checked:
        logger.warning('answer verdict rejected: the master has not '
                       'checked the answer yet')
        return
    correct = event.get('correct') if isinstance(event, dict) else None
    if not isinstance(correct, bool):
        return  # only a strict True/False is accepted, everything else is dropped
    answer_correct = correct
    emit('update_answer_verdict', {'correct': answer_correct}, broadcast=True)
    logger.info('%s judged the answer of %s as %s'
                % (SESSION_MASTER, current_turn(),
                   'correct' if answer_correct else 'wrong'))


def score_round():
    """Award the credits of the finished round with the fixed four-rule
    formula (no streak or extra modifiers):

    * J is the number of judges - the total players minus the turnuser, the
      session master being the referee and not a judge.
    * Case A, the master judged the answer factually wrong: the turnuser
      loses ``20 * J`` credits (which may go negative), every judge gains
      ``+20``. The peek judgments are not weighed, k stays 0.
    * Case B, the master judged the answer factually correct: the turnuser's
      base points are ``40`` when they peeked at the solution and ``100``
      otherwise. ``k`` counts the judges whose judgment does not match the
      actual peek state; the turnuser gains ``base_points + 30 * k``. Every
      judge who saw through the real peek state (their judgment matches)
      gains ``+40``, a fooled judge gains nothing.
    """
    turn = current_turn()
    if turn is None or answer_correct is None:
        return  # nothing to score without a round or a verdict
    did_peek = turn in peeked_users
    judges = [name for name in connected_users
              if name != SESSION_MASTER and name != turn]
    j = len(judges)
    if answer_correct is False:
        # Case A: factually wrong answer - the judges are not weighed.
        turn_points = -20 * j
        judge_points = {name: 20 for name in judges}
        k = 0
    else:
        # Case B: factually correct answer - base points and fooled-judge bonus.
        base_points = 40 if did_peek else 100
        k = 0
        judge_points = {}
        for name in judges:
            # A judgment matches the real peek state when the judge voted
            # 'peek' and the player did peek - or voted 'ok' and the player
            # did not peek. A matching judge sees through everything.
            if (verdicts.get(name) == 'peek') == did_peek:
                judge_points[name] = 40
            else:
                judge_points[name] = 0
                k += 1
        turn_points = base_points + 30 * k
    credits[turn] = credits.get(turn, 0) + turn_points
    for name, points in judge_points.items():
        credits[name] = credits.get(name, 0) + points
    emit('update_credits', {'credits': dict(credits)}, broadcast=True)
    emit('round_scored',
         {'turnuser': turn,
          'correct': answer_correct,
          'peeked': did_peek,
          'turn_points': turn_points,
          'judge_points': judge_points,
          'k': k,
          'j': j},
         broadcast=True)
    logger.info('round scored: %s %s%s -> %+d, k=%d, j=%d, judges %r'
                % (turn, 'correct' if answer_correct else 'wrong',
                   ' (peeked)' if did_peek else '', turn_points, k, j,
                   judge_points))


@socketio.on('next_turn')
def handle_next_turn(event):
    """Session master only: score the finished round and pass the turn."""
    global turn_index, answer_correct
    global answer_checked
    if not is_admin(request.sid):
        return
    if not turn_order:
        return
    if not round_is_complete():
        missing = missing_round_actions()
        reasons = []
        if missing:
            reasons.append(', '.join(missing))
        if answer_correct is None:
            reasons.append('the Korrekt/Falsch verdict on the answer')
        detail = '; '.join(reasons)
        if not detail:
            detail = 'the answer and all judgments'
        emit('next_turn_rejected',
             {'message': 'Round is not complete, still missing: %s' % detail,
              'missing': missing},
             to=request.sid)
        logger.warning('next turn rejected, still missing: %s' % detail)
        return
    # The round is complete: award the credits before the state is wiped.
    score_round()
    turn_index = (turn_index + 1) % len(turn_order)
    verdicts.clear()
    answers.clear()
    peeked_users.clear()
    answer_correct = None
    answer_checked = False
    emit('update_turn', {'turn': current_turn()}, broadcast=True)
    emit('update_verdicts', {'verdicts': {}}, broadcast=True)
    emit('update_answer_verdict', {'correct': None}, broadcast=True)
    logger.info('turn passed to %s' % current_turn())


@socketio.on('disconnect')
def handle_disconnect():
    """Remove a departed participant and clear their readiness."""
    user_info = sid_to_username.pop(request.sid, None)
    if not user_info:
        return
    username = user_info[1]
    # A username may still be connected through another socket. That happens
    # during the page redirect that starts a session: the new page opens its
    # socket before the old one is cleaned up, and removing the participant
    # here would delete the entry of the socket that is still alive - which
    # makes every redirected client disappear from the user list.
    if any(name == username for _, name in sid_to_username.values()):
        socketio.emit('update_users', list(connected_users.keys()))
        return
    connected_users.pop(username, None)
    ready_users.pop(username, None)  # participant is no longer ready
    socketio.emit('update_users', list(connected_users.keys()))
    socketio.emit('update_ready', {'ready': list(ready_users)})


if __name__ == '__main__':
    # Serves http://localhost:5000 in threading mode with WebSocket support.
    # The flag only silences the "Werkzeug is not for production" guard so the
    # app also starts from IDE tasks and scripts; use waitress/gunicorn for
    # a real deployment instead.
    socketio.run(app, host='localhost', port=5000, allow_unsafe_werkzeug=True)
