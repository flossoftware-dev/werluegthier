/*
 * Shared Socket.IO client for every Werluegthier page.
 * The page templates inline this file inside a script tag; they get
 * processed by Jinja, so no template directives may appear here.
 * The page configuration (username / user_id / controls) is provided by the
 * template through window.werluegthier, because it is only known server side.
 */
(function () {
    var cfg = window.werluegthier || { username: '', user_id: '', controls: false };

    var statusEl = document.getElementById('connection-status');
    var countEl = document.getElementById('user-count');
    var stageEl = document.getElementById('background-status');
    var colorEl = document.getElementById('background-color');
    var presetEl = document.getElementById('background-preset');
    var stageBox = document.getElementById('dynamic-background');
    var modeEl = document.getElementById('background-mode');
    var questionEl = document.getElementById('question-display');
    var questionInput = document.getElementById('question-input');
    var questionBtn = document.getElementById('broadcast-question-btn');
    var tallyEl = document.getElementById('vote-tally');
    var voteBtns = document.querySelectorAll('.vote-btn');
    var readyBtn = document.getElementById('make-ready-btn');
    var readyStatusEl = document.getElementById('ready-status');
    var readyCountEl = document.getElementById('ready-count');
    var readyState = cfg.ready || false;
    var lastReady = [];  // the readiness the server told us about last

    // The arena replaces the plain user list: one rectangle per connected
    // user, the sessionmaster fixed in the middle, the clients on a ring.
    var arenaEl = document.getElementById('user-arena');
    var ringEl = document.getElementById('arena-ring');
    var centerEl = document.getElementById('arena-center');
    var MASTER_NAME = 'admin';
    var arenaTiles = [];
    var allTiles = [];

    // Re-space the ring whenever the arena is resized or the window changes.
    if (window.addEventListener) {
        window.addEventListener('resize', layoutArena);
    }

    var appliedBodyClass = null;
    var appliedBoxClass = null;

    function swapClass(el, cssClass) {
        // Remove only the class that this client previously applied, keep
        // the classes that the template put on the element.
        var previous = el === document.body ? appliedBodyClass : appliedBoxClass;
        if (previous) { el.classList.remove(previous); }
        if (el === document.body) { appliedBodyClass = cssClass; }
        else { appliedBoxClass = cssClass; }
        el.classList.add(cssClass);
    }

    function setStage(data) {
        var cssClass = data.background === 'class' ? data.value : null;
        var color = data.background === 'color' ? data.value : null;

        if (document.body.style) {
            if (cssClass) {
                document.body.style.backgroundColor = '';
                swapClass(document.body, cssClass);
            } else {
                if (appliedBodyClass) { document.body.classList.remove(appliedBodyClass); appliedBodyClass = null; }
                document.body.style.backgroundColor = color;
            }
        }
        if (stageBox) {
            if (cssClass) {
                stageBox.style.backgroundColor = '';
                swapClass(stageBox, cssClass);
            } else {
                if (appliedBoxClass) { stageBox.classList.remove(appliedBoxClass); appliedBoxClass = null; }
                stageBox.style.backgroundColor = color;
            }
        }
    }

    function setStatus(online) {
        if (!statusEl) { return; }
        statusEl.textContent = online ? 'online' : 'offline';
        statusEl.classList.toggle('connected', online);
        statusEl.classList.toggle('disconnected', !online);
    }

    function buildArenaTile(name) {
        var tile = document.createElement('div');
        tile.className = 'arena-tile';
        tile.setAttribute('data-user', name);

        var nameEl = document.createElement('div');
        nameEl.className = 'arena-name';
        nameEl.textContent = name;

        var roleEl = document.createElement('div');
        roleEl.className = 'arena-role';

        tile.appendChild(nameEl);
        tile.appendChild(roleEl);
        return tile;
    }

    function layoutArena() {
        // The master holds the middle, everyone else is spread evenly on a
        // ring around it. With many clients a second inner ring is used.
        if (!arenaEl || arenaTiles.length === 0) { return; }
        var width = arenaEl.clientWidth || arenaEl.offsetWidth || 600;
        var height = arenaEl.clientHeight || arenaEl.offsetHeight || 460;
        var cx = width / 2;
        var cy = height / 2;
        var rings = arenaTiles.length > 8 ? 2 : 1;
        var perRing = Math.ceil(arenaTiles.length / rings);
        var factors = [0.74, 0.44];
        var index = 0;

        for (var r = 0; r < rings; r++) {
            var take = Math.min(perRing, arenaTiles.length - index);
            if (take <= 0) { break; }
            var rx = Math.max(cx * factors[r], 90);
            var ry = Math.max(cy * factors[r], 70);
            for (var k = 0; k < take; k++) {
                var tile = arenaTiles[index++];
                var angle = -Math.PI / 2 + (2 * Math.PI * k / take);
                tile.style.left = (cx + rx * Math.cos(angle)) + 'px';
                tile.style.top = (cy + ry * Math.sin(angle)) + 'px';
            }
        }
    }

    function paintArena() {
        for (var i = 0; i < allTiles.length; i++) {
            var tile = allTiles[i];
            var name = tile.getAttribute('data-user');
            tile.classList.toggle('arena-master', name === MASTER_NAME);
            tile.classList.toggle('arena-you', name === cfg.username);
            tile.classList.toggle('arena-ready', lastReady.indexOf(name) !== -1);
            var role = tile.querySelector('.arena-role');
            if (role) {
                role.textContent = name === MASTER_NAME ? 'Sessionmaster'
                                     : (name === cfg.username ? 'You' : '');
            }
        }
    }

    function renderArena(users) {
        if (!ringEl || !centerEl) { return false; }
        ringEl.innerHTML = '';
        centerEl.innerHTML = '';
        arenaTiles = [];
        allTiles = [];

        var clients = [];
        var hasMaster = false;
        for (var i = 0; i < users.length; i++) {
            if (users[i] === MASTER_NAME && !hasMaster) {
                hasMaster = true;
                // The sessionmaster always occupies the middle of the arena.
                var masterTile = buildArenaTile(users[i]);
                centerEl.appendChild(masterTile);
                allTiles.push(masterTile);
            } else {
                clients.push(users[i]);
            }
        }
        for (var c = 0; c < clients.length; c++) {
            var tile = buildArenaTile(clients[c]);
            ringEl.appendChild(tile);
            arenaTiles.push(tile);
            allTiles.push(tile);
        }

        layoutArena();
        paintArena();
        return true;
    }

    function markReadyEntries() {
        // Paint the ready participants green, in the arena and in a plain list.
        var ul = document.getElementById('user-list');
        if (ul) {
            for (var i = 0; i < ul.children.length; i++) {
                var li = ul.children[i];
                li.classList.toggle('user-ready', lastReady.indexOf(li.textContent.trim()) !== -1);
            }
        }
        paintArena();
    }

    function renderUsers(users) {
        if (countEl) { countEl.textContent = users.length; }
        if (renderArena(users)) { return; }
        // Fall back to the plain list on pages that do not use the arena.
        var ul = document.getElementById('user-list');
        if (!ul) { return; }
        ul.innerHTML = '';
        for (var i = 0; i < users.length; i++) {
            var li = document.createElement('li');
            li.textContent = users[i];
            ul.appendChild(li);
        }
        // The list was just rebuilt, so the readiness has to be repainted.
        markReadyEntries();
    }

    function renderReady(data) {
        lastReady = data && data.ready ? data.ready : [];
        markReadyEntries();
        if (readyCountEl) { readyCountEl.textContent = lastReady.length; }
        readyState = lastReady.indexOf(cfg.username) !== -1;
        if (readyStatusEl) {
            readyStatusEl.textContent = readyState ? 'Ready' : 'Not ready yet';
        }
        if (readyBtn) {
            readyBtn.textContent = readyState ? 'Unready myself' : 'Make myself ready';
        }
    }

    function toggleReady() {
        if (!socket.connected) {
            console.warn('Not connected, readiness not changed');
            return;
        }
        readyState = !readyState;
        socket.emit('set_ready', { ready: readyState });
    }

    function applyBackground(data) {
        if (!data) { return; }
        setStage(data);
        if (stageEl) {
            stageEl.textContent = 'Current stage: ' + data.background + ' ' + data.value;
        }
    }

    function renderQuestion(data) {
        if (!questionEl) { return; }
        questionEl.textContent = data && data.question ? data.question : 'Waiting for the session master...';
    }

    function renderVotes(data) {
        if (!tallyEl) { return; }
        var tally = data && data.tally ? data.tally : {};
        var keys = Object.keys(tally);
        if (keys.length === 0) {
            tallyEl.textContent = 'No votes yet';
        } else {
            tallyEl.textContent = keys.map(function (k) { return k + ': ' + tally[k]; }).join(', ');
        }
    }

    function currentBackgroundPayload() {
        if (modeEl && presetEl && modeEl.value === 'class') {
            return { background_type: 'class', value: presetEl.value };
        }
        return { background_type: 'color', value: colorEl ? colorEl.value : '' };
    }

    function sendBackgroundChange() {
        var payload = currentBackgroundPayload();
        if (!payload.value) {
            console.warn('No background selected, nothing emitted');
            return;
        }
        socket.emit('change_background', payload);
    }

    function startSession() {
        if (!socket.connected) {
            console.warn('Not connected, session not started');
            return;
        }
        socket.emit('start_sessions');
    }

    function sendQuestion() {
        if (!socket.connected) {
            console.warn('Not connected, question not broadcast');
            return;
        }
        var text = questionInput ? questionInput.value : '';
        if (!text) {
            console.warn('No question entered, nothing emitted');
            return;
        }
        socket.emit('question', { question: text });
    }

    function sendVote(option) {
        if (!socket.connected) {
            console.warn('Not connected, vote not sent');
            return;
        }
        socket.emit('vote', { option: option });
    }

    var socket = io({
        auth: {
            username: cfg.username,
            user_id: cfg.user_id
        }
    });

    socket.on('connect', function () {
        setStatus(true);
        // Ask the server for the stage that is currently in use.
        socket.emit('current_background', {});
    });
    socket.on('disconnect', function () { setStatus(false); });
    socket.on('connect_error', function (err) {
        setStatus(false);
        console.error('Socket.IO connection failed:', err);
    });

    // Server -> client updates
    socket.on('update_users', renderUsers);
    socket.on('update_background', applyBackground);
    socket.on('update_question', renderQuestion);
    socket.on('update_votes', renderVotes);
    socket.on('update_ready', renderReady);
    socket.on('rate_limited', function (data) {
        console.warn(data && data.message ? data.message : 'Rate limited');
    });
    socket.on('session_not_ready', function (data) {
        console.warn(data && data.message ? data.message : 'Session not ready yet');
    });

    socket.on('redirect_event', function (url) {
        // Only same-origin paths are acceptable ("/adminsession", "/usersession/player1").
        if (typeof url !== 'string' || url.charAt(0) !== '/' || url.indexOf('//') === 1) {
            console.warn('Ignoring invalid redirect URL:', url);
            return;
        }
        window.location.href = url;
    });

    // The ready button works on every user page (not only the master).
    if (readyBtn) {
        readyBtn.addEventListener('click', toggleReady);
    }

    // Vote buttons are wired on every page that has them (users + admin).
    for (var i = 0; i < voteBtns.length; i++) {
        var btn = voteBtns[i];
        var option = btn.getAttribute('data-option');
        if (option) {
            btn.addEventListener('click', function () { sendVote(option); });
        }
    }

    // Session master only: wire the control panel to the socket.
    if (cfg.controls) {
        var applyBtn = document.getElementById('apply-background-btn');
        if (applyBtn) {
            applyBtn.addEventListener('click', sendBackgroundChange);
        }
        var startBtn = document.getElementById('start-session-btn');
        if (startBtn) {
            startBtn.addEventListener('click', startSession);
        }
        if (questionBtn) {
            questionBtn.addEventListener('click', sendQuestion);
        }
    }
})();
