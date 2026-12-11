"""Functional checks for the realtime session handling of Werluegthier.

Run with:  venv\\Scripts\\python.exe test_session_handling.py

The checks use the Flask-SocketIO test client, so neither a browser nor a
running server is needed: every event the handlers emit is stored in the
per-client queue and can be inspected with ``get_received()``.
"""
from app import app, socketio
import app as app_module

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
    """Drop every cached test client so a check starts from a clean room."""
    for test_client in _clients.values():
        # flask_socketio raises 'not connected' when disconnect() is called
        # on a client that is already gone, so only stop the live ones.
        if test_client.is_connected():
            test_client.disconnect()
    _clients.clear()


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
    assert events_of(drain(player1), 'redirect_event')[-1] == '/usersession/player1'

    # The URLs the clients are sent to are guarded per identity.
    assert logged_in_http('player1').get('/usersession/player1').status_code == 200
    assert logged_in_http('admin').get('/adminsession').status_code == 200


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
    assert events_of(drain(player1), 'redirect_event')[-1] == '/usersession/player1'
    assert events_of(drain(player2), 'redirect_event')[-1] == '/usersession/player2'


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
             test_unready_removes_the_participant_from_the_ready_list]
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




