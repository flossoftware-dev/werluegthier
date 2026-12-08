# Werluegthier Session Handling Overview

> **Status update 2026-12-07 — the core feature below is DONE.**
> The realtime background pipeline now works end to end; the "🚧 / RED"
> sections further down describe the state *before* this change and are kept
> as background only.

## What runs now (verified)

* One Flask process serves all pages (`localhost:5000`) **and** the Socket.IO
  layer, so a browser can open a WebSocket to the same origin. `allow_unsafe_werkzeug=True`
  was added to `socketio.run(...)` so the dev server also starts from IDE tasks/scripts.
* Every socket client authenticates with the Flask session identity
  (`io({ auth: { username, user_id } })`); the server maps `sid → (user_id, username)`,
  so the session master, the reload of a user page, and disconnects all know who is who.
* The current stage lives on the server in `current_background`. A change made in the
  session master window is broadcast with `emit('update_background', ..., broadcast=True)`
  and is replayed to every client that connects or reloads afterwards
  (`current_background` round trip on connect) — so the colour stays in sync everywhere.
* One shared browser client (`templates/socket_client.js`, inlined by every template)
  handles `update_users`, `update_background`, `redirect_event` and the connection indicator;
  the master's controls are wired there (`controls: true` in the two admin templates).
* "Solid color" mode sets `document.body.style.backgroundColor`, "Preset stage" mode
  adds one of the existing stage classes from `static/css/styles.css`
  (`.background-stage1`, `.bg-color-red`, ...) to the body.
* Incoming payloads are whitelisted (`HEX_COLOR_RE`, `RGB_COLOR_RE`, `CSS_CLASS_RE`);
  anything else falls back to `#2c3e50`, so no markup can be injected into a client page.
* `start_sessions` sends each client to its own view (`/adminsession`, `/usersession/<user>`),
  and those routes check the logged-in identity.

Verification: `venv\Scripts\python.exe test_session_handling.py` → 8/8 checks pass,
plus a live server run driven by `socket.io-client` (two clients, background changes,
sanitized payload, redirects, disconnect) which showed all events arriving.

Files: `app.py` (state + routes + socket handlers), `templates/socket_client.js`
(shared client), `templates/{index,loggedin,sessionmaster,adminsession,usersession}.html`,
`test_session_handling.py`. `app.py.bak` and `templates/sessionmaster.html.bak` still hold
the previous, not-yet-committed version of those two files.

---


## 🎮 Project Summary

**Werluegthier** is a real-time gameshow application where multiple users can connect, and one session master can control the experience by changing webpage backgrounds (or other page elements) in realtime for all connected user sessions using WebSocket technology.

---

## ✅ What Has Been Done

### 1. Core Architecture
- **Flask Backend** with Flask-SocketIO for real-time bidirectional communication
- **Python UUID generation** for unique session identifiers per browser
- **Session-based authentication** tracking usernames and user IDs
- **Socket.IO integration** broadcasting updates to all connected clients

### 2. Template System (Jinja2)
Located in `templates/` folder:

#### [`index.html`](templates/index.html) - Login Page
- Welcome page for username entry
- Two login options:
  - Regular user session (enter username)
  - Session master login (admin role)
- Redirects to appropriate dashboard based on role

#### [`loggedin.html`](templates/loggedin.html) - User Dashboard
- Displays current connected users list
- Shows real-time socket.IO updates for all connected participants
- Ready for future content display integration

#### [`usersession.html`](templates/usersession.html) - User Content Area
- Placeholder for actual gameshow content
- Real-time user list display
- Socket connection maintained

#### [`sessionmaster.html`](templates/sessionmaster.html) - Session Master Dashboard
- Admin panel with:
  - Connected users list (real-time updates)
  - "Start Sessions" button to initialize broadcast sessions
  - Client-side Socket.IO listener for background changes
  - Redirect validation for security

#### [`adminsession.html`](templates/adminsession.html) - Admin Session Handler
- Alternative admin interface
- Displays connected clients

### 3. Real-time Communication
- **Socket.IO client library** loaded from CDN (v4.7.5)
- Two-way event flow:
  - Server → Clients: `update_users` events broadcasting new connected users
  - Server → All: `redirect_event` for changing page content/backgrounds
  - Client → Server: `start_sessions` to trigger broadcast actions

### 4. Flask App (`app.py`)
Implemented features:
- **GET/POST route handling** for login flow
- **User ID generation** using `uuid.uuid4()` per browser session
- **Session management**: Stores username and user_id in Flask sessions
- **Real-time broadcasting**: Socket.IO emit to all connected clients
- **Cleanup on disconnect**: Removes users from tracking when they leave
- **Cache control headers**: Forces latest content render on each page load

---

## 🚧 What Needs To Be Done For Successful Session Handling

### 1. Background Changing Functionality (CORE FEATURE)
Currently, the session master can trigger redirects but there's NO BACKGROUND CHANGING implemented yet.

#### To implement:
**Backend (`app.py`):**
```python
@socketio.on('change_background')
def change_background(event):
    """Handle background color/theme changes from session master"""
    new_background = event.get('background_type', 'color')
    color_value = event.get('color', '#FF5733')  # hex, or CSS class name
    
    emit('update_background', {
        'background': new_background,
        'value': color_value
    }, broadcast=True)
```

**Client-side (in `sessionmaster.html`):**
```javascript
function sendBackgroundChange(newColor) {
    socket.emit('change_background', {
        background_type: 'color',
        value: newColor
    });
}
```

**Client-side (in `usersession.html`, `loggedin.html`, etc.):**
```javascript
socket.on('update_background', function(data) {
    document.body.style.backgroundColor = data.value;
    // Or if using classes:
    // document.body.className = data.value;
});
```

### 2. User Content Integration
- Add actual gameshow content/elements to the HTML templates
- Replace "Hello world" in [`usersession.html`](templates/usersession.html)
- Create interactive game boards, question displays, voting mechanisms

### 3. Enhanced Visual Feedback
Add CSS styling files:
- Dashboard styles for admin panel
- User session visual indicators (active/inactive status)
- Real-time connection status indicators

### 4. Background Asset Management
Create folder structure in `static/`:
```
werluegthier/
├── static/
│   ├── css/
│   │   ├── styles.css          # Common styling
│   │   ├── admin-panel.css     # Session master UI
│   │   └── user-dashboard.css   # User interface
│   └── backgrounds/            # Background images/colors
│       ├── stage1.html         # Background 1 (HTML/CSS)
│       ├── stage2.html         # Background 2
│       └── game-over.html      # Finale screen
```

### 5. Session Master UI Enhancements
In `sessionmaster.html`:
- Add background selector dropdown/buttons:
  ```html
  <select id="background-select">
      <option value="">Select background...</option>
      <option value="red">Red Stage</option>
      <option value="blue">Blue Studio</option>
      <option value="game1">Game Show #1</option>
      <option value="finale">Finale Screen</option>
  </select>
  ```
- Add background type toggle (color/image/video)
- Real-time user count display

### 6. User Session UI Enhancements
In `usersession.html`, `loggedin.html`:
- Background container div:
  ```html
  <div id="dynamic-background" class="background-stage1">
      <!-- Game content goes here -->
  </div>
  ```
- Connection status indicator (green = connected)
- User name badge

### 7. Error Handling & Edge Cases
Implement in `app.py`:
- Handle socket disconnections gracefully
- Validate incoming background change events (prevent XSS)
- Add rate limiting to background change commands
- Implement max concurrent user limit
- Add reconnection handling for browsers losing connection

### 8. Security Enhancements
- Sanitize user input before rendering in templates
- Add session timeout/auto-logout after inactivity
- Implement CSRF protection for socket events
- Validate background URLs if using image backgrounds

### 9. Testing & Validation
Create test scenarios:
- Multiple users connect → verify all see each other
- Session master changes background → verify all users update
- User disconnects → verify session master updates count
- Slow internet reconnection → graceful recovery

### 10. Deployment Readiness
Before deploying to production:
- Generate `.env` file for sensitive config (secret_key, API keys)
- Install dependencies via `pip install flask flask-socketio eventemitter2 python-engineio python-socketio aiohttp`
- Set up proper logging for debugging issues
- Configure WSGI/ASGI server (Gunicorn/uWSGI with nginx or uvicorn/hypercorn)

---

## 📊 Current Status: RED (Critical Feature Missing)

### Blocked Until Completed:
- ❌ **Background changing mechanism not implemented** - Core gameshow feature missing
- ❌ No background asset folder structure
- ❌ No styling/visual feedback layers

### Ready for Development:
- ✅ Flask + Socket.IO foundation working
- ✅ User/session master login flow complete
- ✅ Real-time user list updates functioning
- ✅ Template system in place with Jinja2 integration

---

## 🎯 Priority Order For Implementation

**HIGH PRIORITY (Core functionality):**
1. Implement background change socket handler (backend + client)
2. Create static folder structure for backgrounds/assets
3. Add CSS styling files for visual polish

**MEDIUM PRIORITY (User experience):**
4. Enhance session master panel with background selectors
5. Update user sessions to apply background changes visually
6. Add connection status indicators

**LOW PRIORITY (Polish & Security):**
7. Implement error handling and edge cases
8. Add security measures (XSS prevention, session timeouts)
9. Create comprehensive documentation
10. Set up deployment configuration

---

## 🛠️ Next Steps For You

1. **Create static folder structure:**
   ```powershell
   mkdir static\css
   mkdir static\backgrounds
   mkdir static\images
   ```

2. **Create initial styles file (`static/css/styles.css`)** with:
   - Basic page layout
   - Background container styling
   - User dashboard cards
   - Active session indicators

3. **Extend `app.py`** with background change handlers (see section above)

4. **Update `sessionmaster.html`** to include background selection controls

5. **Update all user-facing templates** to receive and display background changes

6. **Test the full flow** with multiple browser windows open

---

## 📚 Quick Reference Files

| File | Purpose | Location |
|------|---------|----------|
| `app.py` | Flask backend, Socket.IO handlers | Root |
| `templates/index.html` | Login page | /templates/ |
| `templates/sessionmaster.html` | Admin dashboard | /templates/ |
| `templates/usersession.html` | User game area | /templates/ |
| `templates/loggedin.html` | User dashboard | /templates/ |
| `app.py` | Main app logic + Socket.IO handlers | Root |

---

**Ready to build your gameshow!** 🎪

Once the background changing feature is implemented, you'll have a fully functional real-time multiplayer session where the session master can control the visual experience for all participants.
