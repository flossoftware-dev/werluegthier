"""Functional checks for the realtime session handling of Werluegthier.

Run with:  venv\\Scripts\\python.exe test_session_handling.py

The checks use the Flask-SocketIO test client, so neither a browser nor a
running server is needed: every event the handlers emit is stored in the
per-client queue and can be inspected with ``get_received()``.
"""
from app import app, socketio
import app as app_module
import re
import time

_clients = {}


def client(name):
    """Return a live Socket.IO test client for one participant.

    A client that an earlier check disconnected is replaced by a fresh one,
    because emitting on a disconnected test client raises
    ``RuntimeError('not connected')``.
    """
    existing = _clients.get(name)
    if existing is None or not existing.is_connected():
        existing = socketio.test_client(
            app, auth={'username': name, 'user_id': 'uid-' + name})
        _clients[name] = existing
    return existing


def reset_clients():
    """Drop every cached test client so a check starts from a clean room.

    The disconnect handler runs in a background thread, so the server state is
    only cleared after the disconnects have settled - otherwise a late handler
    could remove the entry of the next check.
    """
    for test_client in _clients.values():
        # flask_socketio raises 'not connected' when disconnect() is called
        # on a client that is already gone, so only stop the live ones.
        if test_client.is_connected():
            test_client.disconnect()
    _clients.clear()
    deadline = time.time() + 2.0
    while time.time() < deadline and app_module.sid_to_username:
        time.sleep(0.02)
    # The server keeps its own state across checks; a stale entry would change
    # the round order of the next check, so everything is cleared here.
    app_module.connected_users.clear()
    app_module.sid_to_username.clear()
    app_module.ready_users.clear()
    app_module.credits.clear()
    app_module.turn_order.clear()
    app_module.turn_index = 0
    app_module.verdicts.clear()
    app_module.answers.clear()
    app_module.peeked_users.clear()
    app_module.answer_correct = None
    app_module.answer_checked = False


def drain(test_client, name=None):
    """All packets this client received since the last call (drains the queue).

    Pass ``name`` to keep only the packets of that event.
    """
    packets = test_client.get_received()
    if name is not None:
        packets = [pkt for pkt in packets if pkt['name'] == name]
    return packets


def events_of(packets, name):
    """Payloads of the event 'name' out of a list of received packets."""
    return [pkt['args'][0] for pkt in packets if pkt['name'] == name]


def latest_user_list(test_client):
    """The newest update_users list, without draining the queue again."""
    packets = test_client.get_received()
    lists = events_of(packets, 'update_users')
    return lists[-1] if lists else None


def latest_ready(test_client):
    """The newest readiness list this client received (drains the queue)."""
    packets = drain(test_client, 'update_ready')
    return packets[-1]['args'][0]['ready'] if packets else []


def logged_in_http(username):
    """A Flask test client that has been through the login form."""
    http = app.test_client()
    http.post('/', data={'username': username})
    return http


def test_login_routes():
    http = app.test_client()
    assert http.get('/').status_code == 200
    assert 'Enter Your Username' in http.get('/').text

    r = http.post('/', data={'username': 'player1'})
    assert r.status_code == 302
    assert r.headers['Location'] == '/loggedin/player1'

    page = http.get('/loggedin/player1')
    assert page.status_code == 200
    assert 'You are connected as player1' in page.text

    # This browser logged in as player1, so other identities stay off limits.
    assert http.get('/usersession/player2').status_code == 302
    assert http.get('/adminsession').status_code == 302

    admin_http = logged_in_http('admin')
    page = admin_http.get('/sessionmaster/admin')
    assert page.status_code == 200
    assert 'Session Master Control Panel' in page.text
    assert 'Start session with connected users' in page.text


def test_user_list_is_broadcast_to_everyone():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')

    # Everyone, including the newcomer, receives the full list.
    for test_client, expected in [(admin, ['admin']),
                                  (player1, ['admin', 'player1'])]:
        packets = drain(test_client)
        lists = events_of(packets, 'update_users')
        assert lists, 'no update_users event received'
        for name in expected:
            assert name in lists[-1], (name, lists[-1])

    player2 = client('player2')
    assert 'player2' in events_of(drain(player2), 'update_users')[-1]
    assert 'player2' in latest_user_list(admin)
    assert 'player2' in latest_user_list(player1)

    player2.disconnect()
    assert 'player2' not in latest_user_list(admin)
    assert 'player2' not in latest_user_list(player1)


def test_payloads_are_sanitized_before_they_reach_a_client():
    """Malformed or out-of-policy payloads are dropped, never forwarded."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    drain(admin)
    drain(player1)

    # A question must be a dict with a short string field; anything else is
    # dropped silently instead of being broadcast.
    admin.emit('question', 'not-a-dict')
    admin.emit('question', {'question': 'x' * 500})
    admin.emit('question', {'question': 42})
    for test_client in (admin, player1):
        assert not events_of(drain(test_client), 'update_question')

    # A well-formed question passes through to everybody.
    admin.emit('question', {'question': 'Was ist 2 + 2?'})
    for test_client in (admin, player1):
        got = events_of(drain(test_client), 'update_question')
        assert got and got[-1]['question'] == 'Was ist 2 + 2?', got

    # Only the preset vote options are counted; junk votes change nothing.
    admin.emit('vote', {'option': 'E'})
    admin.emit('vote', 'not-a-dict')
    for test_client in (admin, player1):
        assert not events_of(drain(test_client), 'update_votes')
    admin.emit('vote', {'option': 'A'})
    got = events_of(drain(admin), 'update_votes')
    assert got and got[-1]['tally'] == {'A': 1}, got

    # Only 'ok' and 'peek' are accepted judgments; anything else is dropped.
    admin.emit('set_verdict', {'verdict': 'maybe'})
    admin.emit('set_verdict', 'not-a-dict')
    assert not events_of(drain(admin), 'update_verdicts')


def test_start_session_sends_every_client_to_its_own_view():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')

    # Every non-admin participant must be ready before the session can start.
    player1.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    assert events_of(drain(admin), 'redirect_event')[-1] == '/adminsession'
    # The participants land on the "session has started" page.
    assert events_of(drain(player1), 'redirect_event')[-1] == \
        '/sessionstarted/player1'

    # The URLs the clients are sent to are guarded per identity.
    assert logged_in_http('player1').get(
        '/sessionstarted/player1').status_code == 200
    assert logged_in_http('admin').get('/adminsession').status_code == 200
    assert logged_in_http('player1').get(
        '/usersession/player1').status_code == 200


def test_pages_are_wired_to_the_socket_layer():
    master = logged_in_http('admin').get('/sessionmaster/admin').text
    assert 'start-session-btn' in master
    assert 'controls: true' in master
    assert "socket.on('update_question'" in master  # shared client inlined
    # The question panel is hidden on the pre-start control page; it only
    # shows up on the stage page after the session was started.
    assert "page: 'control'" in master
    stage = logged_in_http('player1').get('/usersession/player1').text
    assert 'dynamic-background' in stage
    assert 'controls: false' in stage
    assert 'session-title' in stage


def test_disconnect_removes_the_client_for_everyone_else():
    reset_clients()
    spectator = client('spectator')
    spectator.disconnect()
    assert 'spectator' not in latest_user_list(client('player1'))
    assert client('player1').is_connected()


def test_ready_button_is_present_on_loggedin():
    http = logged_in_http('player1')
    page = http.get('/loggedin/player1')
    assert 'make-ready-btn' in page.text
    assert 'ready-status' in page.text
    assert 'Make myself ready' in page.text


def test_set_ready_broadcast_reaches_all_clients():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    drain(admin)
    drain(player1)
    drain(player2)

    player1.emit('set_ready', {'ready': True})
    for test_client, expected in [(admin, ['player1']),
                                  (player1, ['player1']),
                                  (player2, ['player1'])]:
        got = events_of(drain(test_client), 'update_ready')
        assert got, 'no update_ready event'
        assert 'player1' in got[-1]['ready'], got[-1]


def test_start_session_is_gated_on_readiness():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    drain(admin)
    drain(player1)
    drain(player2)

    # Not every participant is ready -> the session cannot start.
    admin.emit('start_sessions')
    got = events_of(drain(admin), 'session_not_ready')
    assert got, 'no session_not_ready event'
    assert 'player2' in got[-1]['message'], got[-1]
    assert not events_of(drain(player1), 'redirect_event')

    # Every non-admin participant is now ready -> the session starts.
    player1.emit('set_ready', {'ready': True})
    player2.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    assert events_of(drain(admin), 'redirect_event')[-1] == '/adminsession'
    assert events_of(drain(player1), 'redirect_event')[-1] == \
        '/sessionstarted/player1'
    assert events_of(drain(player2), 'redirect_event')[-1] == \
        '/sessionstarted/player2'


def test_disconnect_clears_readiness():
    reset_clients()
    player1 = client('player1')
    admin = client('admin')

    player1.emit('set_ready', {'ready': True})
    assert 'player1' in latest_ready(admin), latest_ready(admin)

    player1.disconnect()
    ready = latest_ready(admin)
    assert 'player1' not in ready, ready


def test_unready_removes_the_participant_from_the_ready_list():
    reset_clients()
    player1 = client('player1')
    admin = client('admin')

    player1.emit('set_ready', {'ready': True})
    assert latest_ready(admin) == ['player1'], latest_ready(admin)

    # Unreadying has to remove the name for real, otherwise it stays green
    # in the user list and the button can never be toggled back.
    player1.emit('set_ready', {'ready': False})
    assert 'player1' not in latest_ready(admin), latest_ready(admin)

    # ...and the participant can become ready again afterwards.
    player1.emit('set_ready', {'ready': True})
    assert 'player1' in latest_ready(admin), latest_ready(admin)


def test_connected_users_are_shown_as_an_arena():
    """Every user gets a rectangle; the old bottom list is gone."""
    http = logged_in_http('player1')

    welcome = http.get('/loggedin/player1').text
    assert 'user-arena' in welcome
    assert 'arena-center' in welcome
    assert 'arena-ring' in welcome
    # The rectangle display replaced the list at the bottom of the page.
    assert 'id="user-list"' not in welcome
    assert 'you are part of the show' in welcome

    for path in ('/sessionmaster/admin', '/adminsession'):
        page = logged_in_http('admin').get(path).text
        assert 'user-arena' in page, path
        assert 'arena-center' in page, path
        assert 'id="user-list"' not in page, path

    # The arena markup and its styles are served together with the pages.
    css = http.get('/static/css/styles.css').text
    assert '.arena-tile' in css
    assert '.arena-master' in css


def test_started_session_page_shows_the_notice():
    """After the start every participant sees a "session has started" page."""
    http = logged_in_http('player1')
    page = http.get('/sessionstarted/player1')
    assert page.status_code == 200
    assert 'Session hat begonnen' in page.text
    # The page keeps the stage content: arena, question and the game controls.
    assert 'user-arena' in page.text
    assert 'arena-center' in page.text
    assert 'session-title' in page.text
    # The round-based game: the yellow arena border marks the turn, the
    # headline holds the question, plus answer bar and judgment buttons.
    assert 'answer-input' in page.text
    assert 'verdict-ok-btn' in page.text
    assert 'verdict-peek-btn' in page.text
    # The old A/B/C/D voting is replaced by the game mechanics.
    assert 'vote-btn' not in page.text

    # It is wired to the socket layer like the other stage pages.
    assert "socket.on('update_users'" in page.text
    assert 'controls: false' in page.text

    # The session master sees the same notice in their control panel.
    master = logged_in_http('admin').get('/adminsession').text
    assert 'Session hat begonnen' in master
    assert 'session-live-banner' in master


def test_started_session_page_is_guarded_per_identity():
    """Only the participant themself may open their own started page."""
    # A foreign identity is sent back to the login form.
    http = app.test_client()
    http.post('/', data={'username': 'player2'})
    assert http.get('/sessionstarted/player1').status_code == 302

    # The session master does not get a participant page.
    page = logged_in_http('admin').get('/sessionstarted/admin')
    assert page.status_code == 302


def test_participant_survives_a_page_redirect():
    """A redirect opens a new socket before the old one is cleaned up.

    Starting a session sends every client to another page, so the previous
    socket disconnects while the new one is already registered. The stale
    disconnect must not delete the participant that is still connected.
    """
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player1.emit('set_ready', {'ready': True})
    drain(admin)
    drain(player1)

    # The new page of the same participant connects first...
    new_socket = socketio.test_client(app, auth={'username': 'player1',
                                                 'user_id': 'uid-player1'})
    # ...and only afterwards the old socket reports its disconnect.
    player1.disconnect()

    assert new_socket.is_connected()
    assert 'player1' in app_module.connected_users, app_module.connected_users
    got = latest_user_list(new_socket)
    assert got is not None and 'player1' in got, got
    assert 'admin' in got, got

    # A participant who really leaves is still removed.
    new_socket.disconnect()
    assert 'player1' not in app_module.connected_users, \
        app_module.connected_users
    assert 'player1' not in latest_user_list(admin)


def test_one_browser_can_run_several_tabs():
    """Tabs of one browser share the session cookie and keep their identity.

    Every login overwrites ``session['username']``, so relying on that key
    alone would bounce all tabs except the most recent one back to the login
    page - which is exactly what happened when the master started a session.
    """
    browser = app.test_client()
    browser.post('/', data={'username': 'player1'})
    browser.post('/', data={'username': 'player2'})
    browser.post('/', data={'username': 'admin'})  # the cookie now holds admin

    for path in ('/loggedin/player1', '/sessionstarted/player1',
                 '/loggedin/player2', '/sessionstarted/player2',
                 '/sessionmaster/admin', '/adminsession'):
        assert browser.get(path).status_code == 200, path

    # Each tab authenticates its socket with its own user_id, so the three
    # identities must not collapse into one.
    ids = {}
    for name in ('player1', 'player2', 'admin'):
        base = '/sessionstarted/'
        path = '/adminsession' if name == 'admin' else base + name
        html = browser.get(path).get_data(as_text=True)
        ids[name] = re.search(r'user_id: "([^"]+)"', html).group(1)
    assert len(set(ids.values())) == 3, ids


def test_credits_start_at_zero_for_every_session():
    """Every session starts with a clean score board of 0 for all users."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    late = client('latecomer')
    for test_client in (admin, player1, player2, late):
        drain(test_client)

    # The newcomer is on the board right away, with 0 credits.
    newcomer = client('late_joiner')
    on_board = events_of(drain(newcomer), 'update_credits')
    assert on_board, 'no update_credits for the late joiner'
    assert on_board[-1]['credits'].get('late_joiner') == 0, on_board[-1]

    player1.emit('set_ready', {'ready': True})
    player2.emit('set_ready', {'ready': True})
    late.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')

    # Everybody connected at start time is told the fresh score board.
    for test_client in (admin, player1, player2, late):
        got = events_of(drain(test_client), 'update_credits')
        assert got, 'no update_credits for %s' % test_client
        board = got[-1]['credits']
        assert board, board
        nonzero = {k: v for k, v in board.items() if v != 0}
        assert not nonzero, ('credits are not all zero: %r' % nonzero)

    # The server keeps the board for the whole session.
    assert app_module.credits, 'credits were never initialised'
    values = app_module.credits.values()
    assert all(value == 0 for value in values), app_module.credits
    assert 'latecomer' in app_module.credits, app_module.credits


def test_round_based_game_flow():
    """Round-based core game: turn, question, answer and judgment."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    for test_client in (admin, player1, player2):
        drain(test_client)

    player1.emit('set_ready', {'ready': True})
    player2.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    # The turn event is taken from the packets of the start, not drained away.
    start_packets = {}
    for test_client in (admin, player1, player2):
        start_packets[test_client] = drain(test_client)

    # The first non-admin participant is up, everybody is told about it.
    turns = events_of(start_packets[admin], 'update_turn')
    assert turns and turns[-1]['turn'] == 'player1', turns
    assert app_module.current_turn() == 'player1', app_module.turn_order

    # The question is broadcast to every client and replaces the headline.
    admin.emit('question', {'question': 'Hauptstadt von Deutschland?'})
    for test_client in (admin, player1, player2):
        got_question = events_of(drain(test_client), 'update_question')
        assert got_question and \
            got_question[-1]['question'] == 'Hauptstadt von Deutschland?', \
            (test_client, got_question)

    # The answer is broadcast to every client - it is displayed exactly
    # where the judges make their decision.
    player1.emit('submit_answer', {'answer': 'Berlin'})
    for test_client in (admin, player1, player2):
        got = events_of(drain(test_client), 'receive_answer')
        assert got and got[-1]['answer'] == 'Berlin', (test_client, got)

    # The other participant judges; everybody sees the judgment.
    player2.emit('set_verdict', {'verdict': 'ok'})
    for test_client in (admin, player1, player2):
        got = events_of(drain(test_client), 'update_verdicts')
        assert got and got[-1]['verdicts'] == {'player2': 'ok'}, got

    # The player whose turn it is does not judge themself.
    player1.emit('set_verdict', {'verdict': 'peek'})
    assert not events_of(drain(player1), 'update_verdicts')

    # Without the master's Korrekt/Falsch verdict the round is not
    # complete and no credits are awarded.
    admin.emit('next_turn', {})
    got = events_of(drain(admin), 'next_turn_rejected')
    assert got and 'Korrekt/Falsch' in got[-1]['message'], got

    # The master must press "Prüfen" first: until the answer was checked
    # (and the solution revealed to the master), the verdict is dropped.
    admin.emit('set_answer_verdict', {'correct': True})
    for test_client in (admin, player1, player2):
        assert not events_of(drain(test_client), 'update_answer_verdict'), \
            test_client

    # The check reveals the stored solution privately to the master. This
    # question is not in the bank, so the stored answer stays empty.
    admin.emit('check_answer', {})
    reveal = events_of(drain(admin), 'solution_reveal')
    assert reveal and \
        reveal[-1]['question'] == 'Hauptstadt von Deutschland?', reveal
    assert reveal[-1]['answer'] == '', reveal
    for test_client in (player1, player2):
        assert not events_of(drain(test_client), 'solution_reveal'), \
            test_client

    # The master judges the answer; everybody sees the verdict.
    admin.emit('set_answer_verdict', {'correct': True})
    for test_client in (admin, player1, player2):
        got = events_of(drain(test_client), 'update_answer_verdict')
        assert got and got[-1]['correct'] is True, (test_client, got)

    # Now the master passes the turn; the round is scored first, then the
    # judgments of the round are cleared.
    admin.emit('next_turn', {})
    packets = drain(admin)
    turns = events_of(packets, 'update_turn')
    assert turns and turns[-1]['turn'] == 'player2', turns
    scored = events_of(packets, 'round_scored')
    assert scored and scored[-1]['turnuser'] == 'player1', scored
    # Case B, correct and nobody peeked: +100 for the turnuser; the single
    # judge voted 'ok' (matching) and gains +40.
    assert app_module.credits.get('player1') == 100, app_module.credits
    assert app_module.credits.get('player2') == 40, app_module.credits
    got = events_of(drain(player2), 'update_verdicts')
    assert got and got[-1]['verdicts'] == {}, got

    # A participant who is not up may not answer.
    player1.emit('submit_answer', {'answer': 'Falsch'})
    assert not events_of(drain(admin), 'receive_answer')

    # The game styles ship with the pages.
    css = app.test_client().get('/static/css/styles.css').text
    for needle in ('.arena-turn', '.arena-verdict-ok', '.arena-verdict-peek',
                   '.answer-input', '.verdict-ok-btn', '.verdict-peek-btn'):
        assert needle in css, needle


def test_next_turn_is_gated_on_a_complete_round():
    """The turn passes only when the turnuser answered and every other
    participant judged; a reloaded tab sees the running answer again."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    for test_client in (admin, player1, player2):
        drain(test_client)

    player1.emit('set_ready', {'ready': True})
    player2.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    for test_client in (admin, player1, player2):
        drain(test_client)

    # The master asks the question the round is about. Without a question the
    # "Prüfen" button has nothing to reveal, so the check would stay silent.
    admin.emit('question', {'question': 'Hauptstadt von Deutschland?'})
    for test_client in (admin, player1, player2):
        drain(test_client)

    # Nobody has answered yet -> the master may not pass the turn, and the
    # rejection names the participants whose action is missing.
    admin.emit('next_turn', {})
    got = events_of(drain(admin), 'next_turn_rejected')
    assert got, 'next_turn was not rejected'
    assert 'player1' in got[-1]['message'], got[-1]
    assert app_module.current_turn() == 'player1', app_module.turn_order

    # The turnuser answered, but player2 has not judged yet.
    player1.emit('submit_answer', {'answer': 'Berlin'})
    for test_client in (admin, player1, player2):
        drain(test_client)
    admin.emit('next_turn', {})
    got = events_of(drain(admin), 'next_turn_rejected')
    assert got, 'next_turn was not rejected'
    assert 'player2' in got[-1]['message'], got[-1]
    assert app_module.current_turn() == 'player1', app_module.turn_order

    # A tab that reloads mid-round receives the running answer again, so
    # the gate can be rebuilt after the refresh.
    reloaded = client('player3')
    got = events_of(drain(reloaded), 'receive_answer')
    assert got and got[-1]['answer'] == 'Berlin', got

    # The newcomer joined the round and still has to judge.
    admin.emit('next_turn', {})
    assert events_of(drain(admin), 'next_turn_rejected'), 'not rejected'

    player2.emit('set_verdict', {'verdict': 'ok'})
    reloaded.emit('set_verdict', {'verdict': 'peek'})
    for test_client in (admin, player2, reloaded):
        drain(test_client)

    # Every participant action is in, but the master has not judged the
    # answer yet -> still rejected, now naming the missing verdict.
    admin.emit('next_turn', {})
    got = events_of(drain(admin), 'next_turn_rejected')
    assert got, 'next_turn was not rejected'
    assert 'Korrekt/Falsch' in got[-1]['message'], got[-1]
    assert app_module.current_turn() == 'player1', app_module.turn_order

    # The verdict only counts after the master pressed "Prüfen".
    admin.emit('check_answer', {})
    assert events_of(drain(admin), 'solution_reveal'), 'no solution_reveal'
    admin.emit('set_answer_verdict', {'correct': True})
    for test_client in (admin, player2, reloaded):
        drain(test_client)

    # Every action is in -> the master may pass the turn and the round is
    # scored before the state is wiped.
    admin.emit('next_turn', {})
    packets = drain(admin)
    turns = events_of(packets, 'update_turn')
    assert turns and turns[-1]['turn'] == 'player2', turns
    assert not events_of(packets, 'next_turn_rejected'), packets
    assert app_module.current_turn() == 'player2', app_module.turn_order
    # Correct, nobody peeked, but 'reloaded' judged 'peek': a fooled judge,
    # so k = 1 -> turnuser 100 + 30; 'player2' saw the truth and gains +40.
    scored = events_of(packets, 'round_scored')
    assert scored and scored[-1]['k'] == 1, scored
    assert scored[-1]['turn_points'] == 130, scored
    assert app_module.credits.get('player1') == 130, app_module.credits
    assert app_module.credits.get('player2') == 40, app_module.credits
    assert app_module.credits.get('player3') == 0, app_module.credits

    # The stage page ships the gate: the button starts disabled, the client
    # reacts to a rejected turn change, offers the "Prüfen" check and the
    # answer verdict that the check unlocks.
    stage = logged_in_http('admin').get('/adminsession').text
    assert re.search(r'id="next-turn-btn"[^>]*disabled', stage), \
        'next-turn button does not start disabled'
    assert "socket.on('next_turn_rejected'" in stage
    assert 'check-answer-btn' in stage
    assert 'answer-correct-btn' in stage
    assert 'answer-wrong-btn' in stage
    assert "socket.on('solution_reveal'" in stage
    assert "socket.on('update_answer_verdict'" in stage


def test_session_master_name_is_taken_from_the_login_input():
    """The master button makes the typed username the session master."""
    reset_clients()
    try:
        # 1. A plain login does not change the master.
        plain = app.test_client()
        r = plain.post('/', data={'username': 'admin'})
        assert r.status_code == 302
        assert r.headers['Location'] == '/sessionmaster/admin'
        assert app_module.SESSION_MASTER == 'admin'

        # 2. The master button uses the typed name as the session master.
        app_module.connected_users.clear()
        http = app.test_client()
        r = http.post('/', data={'username': 'holly', 'as_master': '1'})
        assert r.status_code == 302
        assert r.headers['Location'] == '/sessionmaster/holly'
        assert app_module.SESSION_MASTER == 'holly'
        page = http.get('/sessionmaster/holly').text
        assert 'master: "holly"' in page

        # 3. The old default is locked out of the master routes.
        assert logged_in_http('admin').get('/sessionmaster/admin') \
            .status_code == 302
    finally:
        app_module.SESSION_MASTER = 'admin'
        reset_clients()


def test_peek_alert_reaches_the_session_master():
    """A peek stays private to the turnuser, but the master is informed."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    for test_client in (admin, player1, player2):
        drain(test_client)

    player1.emit('set_ready', {'ready': True})
    player2.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    for test_client in (admin, player1, player2):
        drain(test_client)

    # A real bank question, so the peek finds a stored solution.
    assert app_module.QUESTIONS, 'question bank is empty'
    entry = app_module.QUESTIONS[0]
    admin.emit('question', {'question': entry['question']})
    for test_client in (admin, player1, player2):
        drain(test_client)

    # A participant who is not up may not peek and triggers no alert.
    player2.emit('peek_answer', {})
    assert not events_of(drain(player2), 'peek_result')
    assert not events_of(drain(admin), 'peek_alert')

    # The turnuser receives the solution privately...
    player1.emit('peek_answer', {})
    got = events_of(drain(player1), 'peek_result')
    assert got and got[-1]['answer'] == entry['answer'], got
    # ...and the session master is informed about the peek.
    alert = events_of(drain(admin), 'peek_alert')
    assert alert and alert[-1]['username'] == 'player1', alert
    assert alert[-1]['question'] == entry['question'], alert
    # The other participant gets neither the solution nor the alert.
    assert not events_of(drain(player2), 'peek_result')
    assert not events_of(drain(player2), 'peek_alert')


def test_answer_verdict_is_master_only():
    """Only the session master may judge the answer, and everyone sees it."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    for test_client in (admin, player1, player2):
        drain(test_client)

    # A participant's verdict is dropped: no event reaches anyone.
    player1.emit('set_answer_verdict', {'correct': True})
    player2.emit('set_answer_verdict', {'correct': False})
    for test_client in (admin, player1, player2):
        assert not events_of(drain(test_client), 'update_answer_verdict'), \
            test_client

    # Only a strict boolean is accepted; strings and junk change nothing.
    admin.emit('set_answer_verdict', {'correct': 'true'})
    admin.emit('set_answer_verdict', 'not-a-dict')
    for test_client in (admin, player1, player2):
        assert not events_of(drain(test_client), 'update_answer_verdict'), \
            test_client

    # Before anyone judged: the check reveals the stored solution of the
    # question privately to the master, and only then may the master pick
    # the factual verdict. This question is not in the bank, so the stored
    # answer stays empty.
    admin.emit('question', {'question': 'Was ist 2 + 2?'})
    admin.emit('check_answer', {})
    got = events_of(drain(admin), 'solution_reveal')
    assert got and \
        got[-1]['question'] == 'Was ist 2 + 2?' and \
        got[-1]['answer'] == '', got
    assert app_module.answer_correct is None, 'verdict set before the check'

    # The master's verdict is broadcast to everybody.
    admin.emit('set_answer_verdict', {'correct': False})
    for test_client in (admin, player1, player2):
        got = events_of(drain(test_client), 'update_answer_verdict')
        assert got and got[-1]['correct'] is False, (test_client, got)

    # The verdict is only accepted after the master checked the answer; a
    # new question closes the check again, so the next verdict is dropped.
    admin.emit('question', {'question': 'Ist Gras grün?'})
    for test_client in (admin, player1, player2):
        drain(test_client)
    admin.emit('set_answer_verdict', {'correct': True})
    for test_client in (admin, player1, player2):
        assert not events_of(drain(test_client), 'update_answer_verdict'), \
            'verdict accepted without a prior check'
    admin.emit('check_answer', {})
    assert events_of(drain(admin), 'solution_reveal'), 'no solution_reveal'
    admin.emit('set_answer_verdict', {'correct': True})
    got = events_of(drain(admin), 'update_answer_verdict')
    assert got and got[-1]['correct'] is True, got

    # A reloaded master tab gets the verdict and the reveal replayed, so the
    # gate and the unlocked selector survive the refresh. A genuinely new
    # socket is needed here: client('admin') would hand back the cached
    # connection, which already saw all events above.
    fresh = socketio.test_client(app, auth={'username': 'admin',
                                            'user_id': 'uid-admin'})
    # One drain for both replays: drain() empties the whole queue, so a
    # second call would only ever see what is left over.
    packets = drain(fresh)
    got = events_of(packets, 'update_answer_verdict')
    assert got and got[-1]['correct'] is True, got
    got = events_of(packets, 'solution_reveal')
    assert got and got[-1]['question'] == 'Ist Gras grün?', got
    fresh.disconnect()


def test_scoring_case_a_wrong_answer():
    """A factually wrong answer costs the turnuser 20 * J credits."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    player3 = client('player3')
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    for test_client in (player1, player2, player3):
        test_client.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    admin.emit('question', {'question': 'Ist die Erde eine Scheibe?'})
    player1.emit('submit_answer', {'answer': 'Ja'})
    player2.emit('set_verdict', {'verdict': 'peek'})
    player3.emit('set_verdict', {'verdict': 'peek'})
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    # Two judges (J = 2): the turnuser loses 40 (possibly below zero), every
    # judge gains +20 - Case A does not weigh the peek judgments at all.
    admin.emit('check_answer', {})
    admin.emit('set_answer_verdict', {'correct': False})
    admin.emit('next_turn', {})
    scored = events_of(drain(admin), 'round_scored')
    assert scored and scored[-1]['correct'] is False, scored
    assert scored[-1]['j'] == 2 and scored[-1]['k'] == 0, scored
    assert scored[-1]['turn_points'] == -40, scored
    assert app_module.credits.get('player1') == -40, app_module.credits
    assert app_module.credits.get('player2') == 20, app_module.credits
    assert app_module.credits.get('player3') == 20, app_module.credits


def test_scoring_case_b_correct_with_real_peek():
    """Correct answer after a peek: base 40 plus 30 per fooled judge."""
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    player2 = client('player2')
    player3 = client('player3')
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    for test_client in (player1, player2, player3):
        test_client.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    # A real bank question, so the peek finds a stored solution.
    assert app_module.QUESTIONS, 'question bank is empty'
    entry = app_module.QUESTIONS[0]
    admin.emit('question', {'question': entry['question']})
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    # The turnuser peeks and answers anyway.
    player1.emit('peek_answer', {})
    drain(player1)
    player1.emit('submit_answer', {'answer': entry['answer']})
    # player2 saw through the peek, player3 was fooled.
    player2.emit('set_verdict', {'verdict': 'peek'})
    player3.emit('set_verdict', {'verdict': 'ok'})
    for test_client in (admin, player1, player2, player3):
        drain(test_client)

    # Correct + peeked -> base 40; one fooled judge (k = 1) -> +30 bonus for
    # the turnuser; the matching judge gains +40, the fooled one nothing.
    admin.emit('check_answer', {})
    admin.emit('set_answer_verdict', {'correct': True})
    admin.emit('next_turn', {})
    scored = events_of(drain(admin), 'round_scored')
    assert scored and scored[-1]['peeked'] is True, scored
    assert scored[-1]['k'] == 1, scored
    assert scored[-1]['turn_points'] == 70, scored
    assert app_module.credits.get('player1') == 70, app_module.credits
    assert app_module.credits.get('player2') == 40, app_module.credits
    assert app_module.credits.get('player3') == 0, app_module.credits


if __name__ == '__main__':
    tests = [test_login_routes,
             test_user_list_is_broadcast_to_everyone,
             test_payloads_are_sanitized_before_they_reach_a_client,
             test_start_session_sends_every_client_to_its_own_view,
             test_pages_are_wired_to_the_socket_layer,
             test_disconnect_removes_the_client_for_everyone_else,
             test_ready_button_is_present_on_loggedin,
             test_set_ready_broadcast_reaches_all_clients,
             test_start_session_is_gated_on_readiness,
             test_disconnect_clears_readiness,
             test_unready_removes_the_participant_from_the_ready_list,
             test_connected_users_are_shown_as_an_arena,
             test_started_session_page_shows_the_notice,
             test_started_session_page_is_guarded_per_identity,
             test_participant_survives_a_page_redirect,
             test_one_browser_can_run_several_tabs,
             test_credits_start_at_zero_for_every_session,
             test_round_based_game_flow,
             test_next_turn_is_gated_on_a_complete_round,
             test_session_master_name_is_taken_from_the_login_input,
             test_peek_alert_reaches_the_session_master,
             test_answer_verdict_is_master_only,
             test_scoring_case_a_wrong_answer,
             test_scoring_case_b_correct_with_real_peek]
    failed = 0
    for test in tests:
        try:
            test()
        except Exception as exc:
            failed += 1
            print('FAIL %s: %r' % (test.__name__, exc))
        else:
            print('ok   %s' % test.__name__)
    print('%d of %d checks passed' % (len(tests) - failed, len(tests)))
