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

DEFAULT_STAGE = {'background': 'color', 'value': '#667eea'}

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


def user_lists(test_client):
    """All user lists received since the last call (oldest first)."""
    return events_of(drain(test_client), 'update_users')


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
    assert 'Apply background for everyone' in page.text


def test_user_list_is_broadcast_to_everyone():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')

    # Everyone, including the client that just connected, receives the full list.
    for test_client, expected in [(admin, ['admin']),
                                  (player1, ['admin', 'player1'])]:
        packets = drain(test_client)
        lists = events_of(packets, 'update_users')
        assert lists, 'no update_users event received'
        for name in expected:
            assert name in lists[-1], (name, lists[-1])
        # The stage a newcomer connects to is the one currently on the stage.
        assert events_of(packets, 'update_background')[-1] == app_module.current_background

    player2 = client('player2')
    assert 'player2' in events_of(drain(player2), 'update_users')[-1]
    assert 'player2' in latest_user_list(admin)
    assert 'player2' in latest_user_list(player1)

    player2.disconnect()
    assert 'player2' not in latest_user_list(admin)
    assert 'player2' not in latest_user_list(player1)


def test_background_change_reaches_all_sessions():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')
    spectator = client('spectator')

    admin.emit('change_background', {'background_type': 'color',
                                     'value': '#ff0000'})

    for test_client in (admin, player1, spectator):
        got = events_of(drain(test_client), 'update_background')
        assert got, 'no update_background event'
        assert got[-1] == {'background': 'color', 'value': '#ff0000'}

    # A page that reloads or connects later sees the stage as it is now.
    latecomer = client('latecomer')
    assert events_of(drain(latecomer), 'update_background')[-1] == {
        'background': 'color', 'value': '#ff0000'}

    # A client asking for the current stage gets only the answer itself.
    latecomer.emit('current_background', {})
    assert events_of(drain(latecomer), 'update_background') == [
        {'background': 'color', 'value': '#ff0000'}]
    assert not user_lists(latecomer)


def test_stage_survives_a_page_reload():
    http = logged_in_http('player1')
    page = http.get('/loggedin/player1')
    assert '#ff0000' in page.text
    assert 'Current stage: color #ff0000' in page.text


def test_payloads_are_sanitized_before_they_reach_a_client():
    admin = client('admin')
    player1 = client('player1')
    drain(admin)
    drain(player1)

    admin.emit('change_background', {'background_type': 'color',
                                     'value': '#0000ff"><script>alert(1)</script>'})
    admin.emit('change_background', {'background_type': 'image',
                                     'value': 'url(evil)'})
    admin.emit('change_background', 'not-a-dict')

    for test_client in (admin, player1):
        got = events_of(drain(test_client), 'update_background')
        assert len(got) == 3, got
        for payload in got:
            assert payload['background'] == 'color'
            assert payload['value'] == '#2c3e50', payload
            assert '<' not in payload['value']

    # A preset CSS class is a legitimate stage and passes unchanged.
    admin.emit('change_background', {'background_type': 'class',
                                     'value': 'bg-color-red'})
    for test_client in (admin, player1):
        assert events_of(drain(test_client), 'update_background')[-1] == {
            'background': 'class', 'value': 'bg-color-red'}


def test_start_session_sends_every_client_to_its_own_view():
    reset_clients()
    admin = client('admin')
    player1 = client('player1')

    # Every non-admin participant must be ready before the session can start.
    player1.emit('set_ready', {'ready': True})
    admin.emit('start_sessions')
    assert events_of(drain(admin), 'redirect_event')[-1] == '/adminsession'
    # The participants land on the "session has started" page.
    assert events_of(drain(player1), 'redirect_event')[-1] == '/sessionstarted/player1'

    # The URLs the clients are sent to are guarded per identity.
    assert logged_in_http('player1').get('/sessionstarted/player1').status_code == 200
    assert logged_in_http('admin').get('/adminsession').status_code == 200
    assert logged_in_http('player1').get('/usersession/player1').status_code == 200


def test_pages_are_wired_to_the_socket_layer():
    master = logged_in_http('admin').get('/sessionmaster/admin').text
    assert 'start-session-btn' in master
    assert 'apply-background-btn' in master
    assert 'controls: true' in master
    assert "socket.on('update_background'" in master  # shared client inlined

    stage = logged_in_http('player1').get('/usersession/player1').text
    assert 'dynamic-background' in stage
    assert 'controls: false' in stage
    assert 'background-status' in stage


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
    assert events_of(drain(player1), 'redirect_event')[-1] == '/sessionstarted/player1'
    assert events_of(drain(player2), 'redirect_event')[-1] == '/sessionstarted/player2'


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
    assert 'question-display' in page.text
    # The round-based game: turn headline, answer bar and judgment buttons.
    assert 'turn-headline' in page.text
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
    assert logged_in_http('admin').get('/sessionstarted/admin').status_code == 302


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
    assert 'player1' not in app_module.connected_users, app_module.connected_users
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
        path = '/adminsession' if name == 'admin' else '/sessionstarted/' + name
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
    assert all(value == 0 for value in app_module.credits.values()), app_module.credits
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

    # The question reaches only the participant whose turn it is.
    admin.emit('question', {'question': 'Hauptstadt von Deutschland?'})
    assert events_of(drain(player1), 'update_question'), \
        'the player up got no question'
    assert not events_of(drain(player2), 'update_question'), \
        'a player who is not up must not get the question'

    # The answer of the player up goes to the session master only.
    player1.emit('submit_answer', {'answer': 'Berlin'})
    got = events_of(drain(admin), 'receive_answer')
    assert got and got[-1]['answer'] == 'Berlin', got
    assert not events_of(drain(player2), 'receive_answer')

    # The other participant judges; everybody sees the judgment.
    player2.emit('set_verdict', {'verdict': 'ok'})
    for test_client in (admin, player1, player2):
        got = events_of(drain(test_client), 'update_verdicts')
        assert got and got[-1]['verdicts'] == {'player2': 'ok'}, got

    # The player whose turn it is does not judge themself.
    player1.emit('set_verdict', {'verdict': 'peek'})
    assert not events_of(drain(player1), 'update_verdicts')

    # The master passes the turn; the judgments of the round are cleared.
    admin.emit('next_turn', {})
    turns = events_of(drain(admin), 'update_turn')
    assert turns and turns[-1]['turn'] == 'player2', turns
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


if __name__ == '__main__':
    tests = [test_login_routes,
             test_user_list_is_broadcast_to_everyone,
             test_background_change_reaches_all_sessions,
             test_stage_survives_a_page_reload,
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
             test_round_based_game_flow]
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




