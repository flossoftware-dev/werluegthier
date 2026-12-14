/*
 * Shared Socket.IO client for every Werluegthier page.
 * The page templates inline this file inside a script tag; they get
 * processed by Jinja, so no template directives may appear here.
 * The page configuration (username / user_id / controls) is provided by the
 * template through window.werluegthier, because it is only known server side.
 */
(function () {
    var cfg = window.werluegthier || { username: '', user_id: '', controls: false };
    var masterName = cfg.master || 'admin';

    var statusEl = document.getElementById('connection-status');
    var countEl = document.getElementById('user-count');
    var questionInput = document.getElementById('question-input');
    var questionBtn = document.getElementById('broadcast-question-btn');
    var tallyEl = document.getElementById('vote-tally');
    var readyBtn = document.getElementById('make-ready-btn');
    var readyStatusEl = document.getElementById('ready-status');
    var readyCountEl = document.getElementById('ready-count');
    var readyState = cfg.ready || false;
    var lastReady = [];  // the readiness the server told us about last

    // Round-based game: headline, answer bar and judgment buttons.
    // The turn is shown by the yellow arena border, not by a text headline.
    var sessionTitleEl = document.getElementById('session-title');
    var playerPanelEl = document.getElementById('question-area');
    var answerInput = document.getElementById('answer-input');
    var answerBtn = document.getElementById('answer-send-btn');
    var judgePanelEl = document.getElementById('judge-panel');
    var verdictOkBtn = document.getElementById('verdict-ok-btn');
    var verdictPeekBtn = document.getElementById('verdict-peek-btn');
    var answerLogEl = document.getElementById('answer-log');
    var nextTurnBtn = document.getElementById('next-turn-btn');
    var answerVerdictStatusEl = document.getElementById('answer-verdict-status');
    var answerCorrectBtn = document.getElementById('answer-correct-btn');
    var answerWrongBtn = document.getElementById('answer-wrong-btn');
    var checkBtn = document.getElementById('check-answer-btn');
    var answerVerdictControlsEl = document.getElementById('answer-verdict-controls');
    var answerVerdictRowEl = document.getElementById('answer-verdict-row');
    var startMessageEl = document.getElementById('start-message');
    var peekBtn = document.getElementById('peek-btn');
    var peekDisplayEl = document.getElementById('peek-display');

    // The control page carries only the player list, the ready counter and
    // the start button: the question panel lives on the stage page, where
    // the round actually runs.

    // The arena replaces the plain user list: one rectangle per connected
    // user, the sessionmaster fixed in the middle, the clients on a ring.
    var arenaEl = document.getElementById('user-arena');
    var ringEl = document.getElementById('arena-ring');
    var centerEl = document.getElementById('arena-center');
    var arenaTiles = [];
    var allTiles = [];
    var lastCredits = {};  // username -> credits, as the server reported them
    var turnUser = null;      // the "turnuser": participant whose turn it is
    var lastVerdicts = {};    // username -> 'ok' | 'peek', as the server reported them
    var lastAnswer = null;    // text of the current answer
    var answerOwner = null;   // username of the participant who answered
    var lastUsers = [];       // connected users as the server reported them
    // The master's factual verdict on the running answer:
    // true (correct), false (wrong) or null (not judged yet). The
    // next-turn gate stays closed until the verdict is set.
    var answerCorrect = null;
    // The master pressed "Prüfen": the correct answer of the current
    // question was revealed privately, which unlocks the Richtig/Falsch
    // selector on the master's page.
    var solutionRevealed = false;

    // Re-space the ring whenever the arena is resized or the window changes.
    if (window.addEventListener) {
        window.addEventListener('resize', layoutArena);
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

        // The game credits sit directly below the name.
        var creditsEl = document.createElement('div');
        creditsEl.className = 'arena-credits';
        creditsEl.textContent = '0';

        // The judgment of a judging participant, below the credits.
        var verdictEl = document.createElement('div');
        verdictEl.className = 'arena-verdict';

        var roleEl = document.createElement('div');
        roleEl.className = 'arena-role';

        tile.appendChild(nameEl);
        tile.appendChild(creditsEl);
        tile.appendChild(verdictEl);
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

    function paintCredits() {
        for (var i = 0; i < allTiles.length; i++) {
            var tile = allTiles[i];
            var el = tile.querySelector('.arena-credits');
            if (!el) { continue; }
            var value = lastCredits[tile.getAttribute('data-user')];
            // A participant the server has not reported yet simply shows 0.
            el.textContent = (typeof value === 'number') ? value : 0;
        }
    }

    function renderCredits(data) {
        lastCredits = (data && data.credits) ? data.credits : {};
        paintCredits();
    }

    function paintVerdicts() {
        for (var i = 0; i < allTiles.length; i++) {
            var tile = allTiles[i];
            var name = tile.getAttribute('data-user');
            var verdict = lastVerdicts[name];
            // The rectangle border follows the judgment: green / red.
            tile.classList.toggle('arena-verdict-ok', verdict === 'ok');
            tile.classList.toggle('arena-verdict-peek', verdict === 'peek');
            var el = tile.querySelector('.arena-verdict');
            if (el) {
                if (name === answerOwner && lastAnswer) {
                    // The answer of the turnuser fills the verdict slot of
                    // their own rectangle - the judges read it right there.
                    el.textContent = lastAnswer;
                } else {
                    el.textContent = verdict === 'ok' ? 'ok gut'
                                     : (verdict === 'peek' ? 'Nachgeschaut!!!11elf' : '');
                }
            }
        }
    }

    function renderVerdicts(data) {
        lastVerdicts = (data && data.verdicts) ? data.verdicts : {};
        paintVerdicts();
        refreshNextTurnBtn();
    }

    function renderAnswerVerdict(data) {
        // The master's factual verdict on the running answer; the next-turn
        // gate stays closed until it is set (null), so the button and the
        // status line follow the server value.
        answerCorrect = (data && typeof data.correct === 'boolean')
                        ? data.correct : null;
        if (answerVerdictStatusEl) {
            answerVerdictStatusEl.textContent = answerCorrect === null
                ? 'offen' : (answerCorrect ? 'Korrekt' : 'Falsch');
            answerVerdictStatusEl.className = answerCorrect === null
                ? 'verdict-status-open'
                : (answerCorrect ? 'verdict-status-correct'
                                 : 'verdict-status-wrong');
        }
        // The active button shows the set verdict in its verdict colour.
        if (answerCorrectBtn) {
            answerCorrectBtn.classList.toggle('active', answerCorrect === true);
        }
        if (answerWrongBtn) {
            answerWrongBtn.classList.toggle('active', answerCorrect === false);
        }
        refreshVerdictSelector();
        refreshMasterControls();
    }

    function refreshVerdictSelector() {
        // The Richtig/Falsch selector stays hidden until the master pressed
        // "Prüfen" (the solution was revealed) or a verdict is already set,
        // so a reloaded tab with a set verdict shows it again right away.
        var visible = solutionRevealed || answerCorrect !== null;
        if (answerVerdictControlsEl) {
            answerVerdictControlsEl.hidden = !visible;
        }
        if (answerVerdictRowEl) {
            answerVerdictRowEl.hidden = !visible;
        }
    }

    function renderSolution(data) {
        // The "Prüfen" click: the correct answer from the question bank is
        // shown to the session master only. It lands in the answer log of
        // the master's question panel and unlocks the Richtig/Falsch
        // selector, so the master can compare the answer before judging.
        solutionRevealed = true;
        refreshVerdictSelector();
        // With the solution revealed the "Prüfen" button has served its
        // purpose and hides until the next answer arrives.
        refreshMasterControls();
        if (!answerLogEl) { return; }
        var stale = answerLogEl.querySelectorAll('.solution-line');
        for (var s = 0; s < stale.length; s++) {
            stale[s].parentNode.removeChild(stale[s]);
        }
        var line = document.createElement('div');
        line.className = 'solution-line';
        line.textContent = (data && data.answer)
            ? 'Richtige Antwort: ' + data.answer
            : 'Keine Lösung für diese Frage hinterlegt.';
        answerLogEl.appendChild(line);
        answerLogEl.style.display = '';
    }

    function renderTurn(data) {
        turnUser = (data && data.turn) ? data.turn : null;
        // The headline prompts the next question - the master's question then
        // replaces this title on every client. The turn itself is marked by
        // the yellow arena border, so there is no separate "X ist dran" line.
        if (sessionTitleEl) {
            sessionTitleEl.textContent = turnUser ? (turnUser + ', bereit für die nächste Frage?') : '';
        }
        // The participant whose turn it is answers; everybody else (the other
        // participants and the session master) judges.
        var myTurn = turnUser === cfg.username;
        if (playerPanelEl) { playerPanelEl.style.display = myTurn ? '' : 'none'; }
        if (judgePanelEl) { judgePanelEl.style.display = (!myTurn && turnUser) ? '' : 'none'; }
        if (answerInput) { answerInput.value = ''; }
        // The peeked solution belongs to the finished round and disappears.
        if (peekDisplayEl) {
            peekDisplayEl.textContent = '';
            peekDisplayEl.style.display = 'none';
        }
        clearAnswer();
        paintArena();
        refreshMasterControls();
    }

    function renderAnswer(data) {
        // The answer is shown in the verdict slot (.arena-verdict) of the
        // arena rectangle of the participant who answered. The master's
        // question panel keeps a copy in its answer log as well.
        lastAnswer = (data && data.answer) ? data.answer : '';
        answerOwner = (data && data.username) ? data.username : null;
        paintVerdicts();
        if (answerLogEl) {
            // Only the previous answer line is replaced; the peek alerts
            // of this round stay, so the master still sees that the
            // player looked up the solution before answering.
            var stale = answerLogEl.querySelectorAll('.answer-line');
            for (var s = 0; s < stale.length; s++) {
                stale[s].parentNode.removeChild(stale[s]);
            }
            var line = document.createElement('div');
            line.className = 'answer-line';
            line.textContent = ((data && data.username)
                                ? data.username + ': ' : '') + lastAnswer;
            answerLogEl.appendChild(line);
            answerLogEl.style.display = '';
        }
        refreshMasterControls();
    }

    function paintArena() {
        for (var i = 0; i < allTiles.length; i++) {
            var tile = allTiles[i];
            var name = tile.getAttribute('data-user');
            tile.classList.toggle('arena-master', name === masterName);
            tile.classList.toggle('arena-you', name === cfg.username);
            tile.classList.toggle('arena-ready', lastReady.indexOf(name) !== -1);
            // The rectangle of the participant whose turn it is is yellow.
            tile.classList.toggle('arena-turn', name === turnUser);
            var role = tile.querySelector('.arena-role');
            if (role) {
                role.textContent = name === masterName ? 'Sessionmaster'
                                     : (name === cfg.username ? 'You' : '');
            }
        }
        // The tiles were (re)built, so the score board has to be repainted.
        paintCredits();
        paintVerdicts();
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
            if (users[i] === masterName && !hasMaster) {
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
        users = users || [];
        lastUsers = users;
        if (countEl) { countEl.textContent = users.length; }
        refreshNextTurnBtn();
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
        // Once every participant is ready again, the start hint vanishes.
        if (startMessageEl && !startMessageEl.hidden && lastUsers.length) {
            var everyoneReady = lastUsers.every(function (name) {
                return name === masterName || lastReady.indexOf(name) !== -1;
            });
            if (everyoneReady) {
                startMessageEl.hidden = true;
                startMessageEl.textContent = '';
            }
        }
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

    function clearAnswer() {
        // A new question or a passed turn clears the answer from the arena
        // tile and from the answer log of the master's question panel.
        lastAnswer = null;
        answerOwner = null;
        if (answerLogEl) {
            answerLogEl.textContent = '';
            answerLogEl.style.display = 'none';
        }
        paintVerdicts();
        // A new question drops the server-side answer too, so the master's
        // next-turn gate has to close again - and the revealed solution of
        // the finished round disappears with it.
        solutionRevealed = false;
        refreshVerdictSelector();
        refreshMasterControls();
    }

    function roundComplete() {
        // The master may pass the turn only once the turnuser answered,
        // every other participant placed their judgment and the master
        // judged the answer as correct or wrong.
        if (!turnUser || !lastAnswer || answerOwner !== turnUser) {
            return false;
        }
        for (var i = 0; i < lastUsers.length; i++) {
            var name = lastUsers[i];
            if (name === masterName || name === turnUser) { continue; }
            if (!lastVerdicts[name]) { return false; }
        }
        if (answerCorrect === null) { return false; }
        return true;
    }

    function refreshNextTurnBtn() {
        if (!nextTurnBtn) { return; }
        var complete = roundComplete();
        nextTurnBtn.disabled = !complete;
        nextTurnBtn.title = complete
            ? '' : 'Warte auf Antwort, alle Urteile und das Antworturteil';
    }

    // Context-aware control visibility for the session master: each button
    // only appears while it makes sense for the running round.
    //   no answer yet       -> Broadcast question only
    //   answer on the table -> Prüfen + the (disabled) next-turn gate
    //   solution revealed   -> the Richtig/Falsch selector takes over
    // The enabled state of the next-turn gate is handled by
    // refreshNextTurnBtn.
    function refreshMasterControls() {
        var answerPending = !!lastAnswer && answerOwner === turnUser;
        if (questionBtn) {
            // A new question is only broadcast between rounds; while an
            // answer waits for its judgment the round owns the panel.
            questionBtn.hidden = answerPending;
        }
        if (checkBtn) {
            // Prüfen only makes sense while an answer waits for its check.
            checkBtn.hidden = !(answerPending && !solutionRevealed);
        }
        if (nextTurnBtn) {
            // The gate appears with the first answer of the round and stays
            // visible (disabled) until the round is complete.
            nextTurnBtn.hidden = !answerPending;
        }
        refreshNextTurnBtn();
    }

    function renderQuestion(data) {
        var question = data && data.question ? data.question : '';
        // The master's question only replaces the hero title - no separate
        // question box is shown on the participant pages.
        if (sessionTitleEl && question) {
            sessionTitleEl.textContent = question;
        }
        // The server drops the answers of the finished round with the new
        // question, so the display has to follow.
        if (peekDisplayEl) {
            peekDisplayEl.textContent = '';
            peekDisplayEl.style.display = 'none';
        }
        clearAnswer();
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

    function sendAnswer() {
        if (!socket.connected) {
            console.warn('Not connected, answer not sent');
            return;
        }
        var text = answerInput ? String(answerInput.value || '').trim() : '';
        if (!text) {
            console.warn('No answer entered, nothing emitted');
            return;
        }
        socket.emit('submit_answer', { answer: text });
        if (answerInput) { answerInput.value = ''; }
    }

    function sendVerdict(verdict) {
        if (!socket.connected) {
            console.warn('Not connected, verdict not sent');
            return;
        }
        socket.emit('set_verdict', { verdict: verdict });
    }

    function sendAnswerVerdict(correct) {
        // Session master only: the factual verdict on the answer of the
        // round; the server drops it from anyone else - and until the
        // master pressed "Prüfen" (checkAnswer).
        if (!socket.connected) {
            console.warn('Not connected, answer verdict not sent');
            return;
        }
        socket.emit('set_answer_verdict', { correct: correct });
    }

    function checkAnswer() {
        // Session master only: reveals the correct answer of the current
        // question privately (solution_reveal) and unlocks the Richtig/Falsch
        // selector; the server drops the request from anyone else.
        if (!socket.connected) {
            console.warn('Not connected, answer not checked');
            return;
        }
        socket.emit('check_answer', {});
    }

    function fmtPoints(points) {
        // '+' before positive point values, negative values keep their sign.
        return (typeof points === 'number' && points > 0 ? '+' : '')
               + (points || 0);
    }

    function renderRoundScored(data) {
        // The scoring summary of the finished round lands in the answer log
        // of the master's question panel; the credits themselves arrive with
        // the update_credits broadcast right before.
        if (!answerLogEl || !data) { return; }
        var line = document.createElement('div');
        line.className = 'round-scored-line';
        var text;
        if (data.correct === false) {
            text = data.turnuser + ' lag falsch: ' + fmtPoints(data.turn_points);
        } else {
            text = data.turnuser + (data.peeked
                                    ? ' lag richtig (nachgeschaut): '
                                    : ' lag richtig: ')
                   + fmtPoints(data.turn_points);
        }
        var judges = data.judge_points || {};
        var names = [];
        for (var name in judges) {
            if (judges.hasOwnProperty(name)) { names.push(name); }
        }
        if (names.length) {
            var parts = [];
            for (var i = 0; i < names.length; i++) {
                parts.push(names[i] + ': ' + fmtPoints(judges[names[i]]));
            }
            text += '  |  Richter ' + parts.join(', ');
        }
        line.textContent = text;
        answerLogEl.appendChild(line);
        answerLogEl.style.display = '';
    }

    function peekAnswer() {
        // Only the participant whose turn it is may look up the solution;
        // the server enforces this as well.
        if (!socket.connected) {
            console.warn('Not connected, solution not requested');
            return;
        }
        socket.emit('peek_answer', {});
    }

    function renderPeek(data) {
        // The solution and its trivia are shown to the peeking player only.
        if (!peekDisplayEl) { return; }
        var lines = [];
        if (data && data.answer) { lines.push('Antwort: ' + data.answer); }
        var hints = (data && data.hints) ? data.hints : [];
        for (var i = 0; i < hints.length; i++) {
            if (hints[i]) { lines.push('• ' + hints[i]); }
        }
        if (!lines.length) {
            lines.push('Keine Lösung für diese Frage hinterlegt.');
        }
        peekDisplayEl.textContent = '';
        for (var j = 0; j < lines.length; j++) {
            var line = document.createElement('div');
            line.className = 'peek-line';
            line.textContent = lines[j];
            peekDisplayEl.appendChild(line);
        }
        peekDisplayEl.style.display = '';
    }

    function renderPeekAlert(data) {
        // Only the session master receives this alert. It lands in the
        // answer log of the question panel, so the master can weigh the
        // peek when judging the answer of the round. The log is cleared
        // with every new question and passed turn.
        var name = (data && data.username) ? data.username : 'Jemand';
        if (!answerLogEl) { return; }
        var line = document.createElement('div');
        line.className = 'peek-alert-line';
        line.textContent = name + ' hat die Lösung nachgeschaut';
        answerLogEl.appendChild(line);
        answerLogEl.style.display = '';
    }

    var socket = io({
        auth: {
            username: cfg.username,
            user_id: cfg.user_id
        }
    });

    socket.on('connect', function () {
        setStatus(true);
    });
    socket.on('disconnect', function () { setStatus(false); });
    socket.on('connect_error', function (err) {
        setStatus(false);
        console.error('Socket.IO connection failed:', err);
    });

    // Server -> client updates
    socket.on('update_users', renderUsers);
    socket.on('update_question', renderQuestion);
    socket.on('update_ready', renderReady);
    socket.on('update_credits', renderCredits);
    socket.on('update_turn', renderTurn);
    socket.on('update_verdicts', renderVerdicts);
    socket.on('update_answer_verdict', renderAnswerVerdict);
    socket.on('solution_reveal', renderSolution);
    socket.on('receive_answer', renderAnswer);
    socket.on('peek_result', renderPeek);
    socket.on('peek_alert', renderPeekAlert);
    socket.on('round_scored', renderRoundScored);
    socket.on('session_not_ready', function (data) {
        var message = (data && data.message) ? data.message
                                             : 'Session not ready yet';
        console.warn(message);
        // The master gets a visible reason next to the start button,
        // not just a console line.
        if (startMessageEl) {
            startMessageEl.textContent = message;
            startMessageEl.hidden = false;
        }
    });
    // The server refused to pass the turn: the round is not complete yet.
    // The button is already disabled, so this only surfaces the reason.
    socket.on('next_turn_rejected', function (data) {
        console.warn(data && data.message ? data.message
                                         : 'Round is not complete yet');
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

    // The player whose turn it is confirms the answer; everybody else judges.
    if (answerBtn) {
        answerBtn.addEventListener('click', sendAnswer);
    }
    if (answerInput) {
        answerInput.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') { sendAnswer(); }
        });
    }
    if (verdictOkBtn) {
        verdictOkBtn.addEventListener('click', function () { sendVerdict('ok'); });
    }
    if (verdictPeekBtn) {
        verdictPeekBtn.addEventListener('click', function () { sendVerdict('peek'); });
    }
    if (peekBtn) {
        peekBtn.addEventListener('click', peekAnswer);
    }

    // Session master only: wire the control panel to the socket.
    if (cfg.controls) {
        var startBtn = document.getElementById('start-session-btn');
        if (startBtn) {
            startBtn.addEventListener('click', startSession);
        }
        if (questionBtn) {
            questionBtn.addEventListener('click', sendQuestion);
        }
        if (checkBtn) {
            checkBtn.addEventListener('click', checkAnswer);
        }
        if (answerCorrectBtn) {
            answerCorrectBtn.addEventListener('click', function () {
                sendAnswerVerdict(true);
            });
        }
        if (answerWrongBtn) {
            answerWrongBtn.addEventListener('click', function () {
                sendAnswerVerdict(false);
            });
        }
        if (nextTurnBtn) {
            nextTurnBtn.addEventListener('click', function () {
                socket.emit('next_turn', {});
            });
        }
        // Paint the initial control state once, before the server replay
        // arrives: with no answer on the table only the broadcast button
        // may be visible.
        refreshMasterControls();
    }
})();
