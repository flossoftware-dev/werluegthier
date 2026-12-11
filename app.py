from flask import Flask, render_template, request, redirect, url_for, session
from flask_socketio import SocketIO, emit, disconnect
import jinja2
import uuid
import re
import logging
import time
import os

# ---------------------------------------------------------------------------
# Logging + deployment configuration
# ---------------------------------------------------------------------------
# INFO-level logs for connects/disconnects/background changes; the format is
# kept compact so the dev console stays readable. For a real deployment run
# the app behind waitress/gunicorn/hypercorn instead of the Werkzeug server.
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('werluegthier')


def load_secret_key():
    """Secret key from SESSION_SECRET_KEY env var or a .env file; fallback
    'development' keeps local runs working without any config at all."""
    key = os.environ.get('SESSION_SECRET_KEY')
    if not key:
        env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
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
app.secret_key = load_secret_key()  # from .env / SESSION_SECRET_KEY, else 'development'
socketio = SocketIO(app)

connected_users = {}  # username: user_id
sid_to_username = {}  # sid: (user_id, username)
change_times = {}     # sid: recent change_background timestamps (rate limit)
vote_counts = {}      # option: number of votes cast for the current question
current_question = '' # the question currently on the stage
ready_users = {}     # set of usernames that are ready (key present == ready)

# ---------------------------------------------------------------------------
# Shared session state
# ---------------------------------------------------------------------------
# The stage every connected client is looking at.  It is kept on the server so
# that clients which connect (or reload) after the session master already
# changed the background are brought up to the current state immediately.
current_background = {'background': 'color', 'value': '#667eea'}
FALLBACK_COLOR = '#2c3e50'

# Only these value shapes are ever accepted, so no markup can be pushed
# into a client page.
USERNAME_RE = re.compile(r'^[A-Za-z0-9_.-]{1,32}$')
HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
RGB_COLOR_RE = re.compile(r'^rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\)$')
CSS_CLASS_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]*$')

# ---------------------------------------------------------------------------
# Limits and guards (error handling / security / deployment)
# ---------------------------------------------------------------------------
MAX_USERS = 20               # max concurrent participants (admin included)
RATE_WINDOW_SECONDS = 10     # rate-limit window for background changes
RATE_MAX_CHANGES = 5         # max accepted changes per window per sid
SESSION_TIMEOUT_SECONDS = 1800  # auto-logout after 30 min of inactivity
QUESTION_MAX_LEN = 200       # max length of a broadcast question
VOTE_OPTIONS = ('A', 'B', 'C', 'D')  # the only vote options accepted


def sanitize_background(event):
    """Return a safe (background_type, value) pair for a background payload."""
    if not isinstance(event, dict):
        return None

    background_type = event.get('background_type', 'color')
    value = event.get('value', '')
    if not isinstance(value, str):
        return None
    value = value.strip()

    if background_type == 'color':
        if HEX_COLOR_RE.match(value) or RGB_COLOR_RE.match(value):
            return ('color', value)
    elif background_type == 'class':
        if CSS_CLASS_RE.match(value):
            return ('class', value)
    return None


def apply_background(background_type, value):
    """Remember the new stage and push it to every connected client."""
    global current_background
    current_background = {'background': background_type, 'value': value}
    emit('update_background', dict(current_background), broadcast=True)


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
    return info is not None and info[1] == 'admin'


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
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        if not username:
            return render_template('index.html', error="Username required")
        if not USERNAME_RE.match(username):
            return render_template(
                'index.html',
                error="Only letters, numbers, '_', '.' and '-' (max. 32) are allowed")
        if len(connected_users) >= MAX_USERS:
            return render_template(
                'index.html',
                error="Session is full - max %d concurrent users" % MAX_USERS)
        session['username'] = username
        session['user_id'] = str(uuid.uuid4())  # Unique per browser session
        session['last_active'] = time.time()
        # Remember this identity for the browser, so tabs that logged in with
        # another username before stay reachable (they share one cookie).
        session.setdefault('identities', {})[username] = session['user_id']
        connected_users[username] = session['user_id']
        logger.info('%s logged in' % username)
        if username == 'admin':
            return redirect(url_for('display_adminpanel', username=username))
        else:
            return redirect(url_for('display_userpanel', username=username))
    return render_template('index.html')


@app.route('/loggedin/<username>')
def display_userpanel(username):
    """User dashboard shown right after login."""
    if not username or username == 'admin' or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('loggedin.html',
                           username=username,
                           users=list(connected_users.keys()),
                           ready=ready_users.get(username, False),
                           background=current_background)


@app.route('/sessionmaster/<username>')
def display_adminpanel(username):
    """Session master control panel: connected clients + background controls."""
    if username != 'admin' or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('sessionmaster.html',
                           username=username,
                           display_name='Sessionmaster',
                           users=list(connected_users.keys()),
                           background=current_background)


@app.route('/adminsession')
def display_adminsession():
    """Session master stage view, used after a session has been started."""
    # identity_matches() instead of session['username']: another tab of the same
    # browser may have logged in since, and the master still has to reach it.
    if not identity_matches('admin'):
        return redirect(url_for('do_login'))
    ensure_identity('admin')
    return render_template('adminsession.html',
                           username='admin',
                           display_name='Sessionmaster',
                           users=list(connected_users.keys()),
                           background=current_background)


@app.route('/sessionstarted/<username>')
def display_session_started(username):
    """Example page shown to a participant once the session has started."""
    if not username or username == 'admin' or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('sessionstarted.html',
                           username=username,
                           users=list(connected_users.keys()),
                           background=current_background)


@app.route('/usersession/<username>')
def display_usersession(username):
    """Stage view of one connected participant after a session has been started."""
    if not username or username == 'admin' or not identity_matches(username):
        return redirect(url_for('do_login'))
    ensure_identity(username)
    return render_template('usersession.html',
                           username=username,
                           users=list(connected_users.keys()),
                           background=current_background)


@app.after_request
def add_header(r):
    """Never serve a cached template render while developing."""
    r.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    r.headers["Pragma"] = "no-cache"
    r.headers["Expires"] = "0"
    return r


# ---------------------------------------------------------------------------
# Realtime (Socket.IO) layer
# ---------------------------------------------------------------------------
@socketio.on('start_sessions')
def start_sessions_windows():
    """Start a session: only when every non-admin participant is ready."""
    if not is_admin(request.sid):
        logger.warning('start_sessions rejected: %s is not the session master'
                       % (sid_to_username.get(request.sid)))
        return  # only the master may move all clients into the session
    # The session master does not have to be ready - only the players do.
    not_ready = [username for sid, (user_id, username)
                 in list(sid_to_username.items())
                 if username != 'admin' and not ready_users.get(username)]
    if not_ready:
        emit('session_not_ready',
             {'message': 'Not ready yet: %s' % ', '.join(not_ready)},
             to=request.sid)
        logger.warning('session start rejected: %s are not ready'
                       % ', '.join(not_ready))
        return
    for sid, (user_id, username) in list(sid_to_username.items()):
        if username == 'admin':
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
    logger.info('%s is %sready' % (username, 'ready' if username in ready_users else 'not'))


@socketio.on('change_background')
def change_background(event):
    """Handle background color/theme changes - session master only."""
    if not is_admin(request.sid):
        logger.warning('change_background rejected: %s is not the session master'
                       % (sid_to_username.get(request.sid)))
        return  # a non-master must not move the stage for everyone
    # Rate limit: at most RATE_MAX_CHANGES within RATE_WINDOW_SECONDS per sid.
    now = time.time()
    recent = [t for t in change_times.get(request.sid, [])
              if now - t < RATE_WINDOW_SECONDS]
    if len(recent) >= RATE_MAX_CHANGES:
        logger.warning('background rate limit hit for sid %s' % request.sid)
        emit('rate_limited', {'message': 'Too many background changes'}, to=request.sid)
        return
    recent.append(now)
    change_times[request.sid] = recent
    sanitized = sanitize_background(event)
    if sanitized is None:
        # Reject anything unexpected instead of forwarding it to the clients.
        sanitized = ('color', FALLBACK_COLOR)
    apply_background(sanitized[0], sanitized[1])
    logger.info('background changed to %s %s' % (sanitized[0], sanitized[1]))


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
        # IMPORTANT: Bring the newcomer up to the stage the others already see.
        emit('update_background', dict(current_background))
        # Bring the newcomer up to the question that is currently on the stage.
        if current_question:
            emit('update_question', {'question': current_question})
        # Bring the newcomer up to the readiness the others already see.
        emit('update_ready', {'ready': list(ready_users)}, broadcast=True)


@socketio.on('current_background')
def handle_current_background(data):
    """A client asks for the current stage -> answer that client only."""
    emit('update_background', dict(current_background))


@socketio.on('question')
def broadcast_question(event):
    """Broadcast the current question to every client (session master only)."""
    if not is_admin(request.sid):
        logger.warning('question rejected: %s is not the session master'
                       % (sid_to_username.get(request.sid)))
        return
    text = sanitize_question(event)
    if text is None:
        return  # unexpected payloads are dropped, not forwarded
    global current_question
    current_question = text
    emit('update_question', {'question': text}, broadcast=True)
    # Reset the vote tally for the new question.
    vote_counts.clear()
    emit('update_votes', {'tally': {}}, broadcast=True)
    logger.info('question broadcast: %s' % text)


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
    ready_users.pop(username, None)  # a departed participant is no longer ready
    socketio.emit('update_users', list(connected_users.keys()))
    socketio.emit('update_ready', {'ready': list(ready_users)})

if __name__ == '__main__':
    # Serves http://localhost:5000 in threading mode with WebSocket support.
    # The flag only silences the "Werkzeug is not for production" guard so the
    # app also starts from IDE tasks and scripts; use waitress/gunicorn for
    # a real deployment instead.
    socketio.run(app, host='localhost', port=5000, allow_unsafe_werkzeug=True)

