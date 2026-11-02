// Admin › Servers: the create/edit dialog.
//
// Shared by two callers that want the same fields: the list page creates, the
// server page edits. `server` null means "create" - which is also what decides
// whether the name field is editable, since a name is fixed after creation.
import React, { useState } from 'react';
import { useAuth } from '../../context/AuthContext';
import api from '../../services/api';

const EMPTY_FORM = {
  name: '',
  hostname: '',
  description: '',
  ports: '16261, 16262',
  default_state: 'stopped',
  idle_sleep_seconds: '0',
  wake_reply_enabled: true,
  wake_message: '',
  timezone: '',
  is_primary: false
};

// What a player is told when their join wakes the server. Mirrors the
// game-server's default and its `{eta}` wording (raknet_door.py), so the
// preview below shows what the connect screen will.
const DEFAULT_WAKE_MESSAGE = 'Server is waking up - reconnect in {eta}.';
const WAKE_MESSAGE_MAX = 200;
const previewWakeMessage = (text) =>
  (text.trim() || DEFAULT_WAKE_MESSAGE).replaceAll('{eta}', 'about 2 minutes');

const formFor = (server) => (server ? {
  name: server.name,
  hostname: server.hostname || '',
  description: server.description || '',
  ports: Array.isArray(server.ports) ? server.ports.join(', ') : '',
  default_state: server.default_state || 'stopped',
  idle_sleep_seconds: String(server.idle_sleep_seconds ?? 0),
  wake_reply_enabled: server.wake_reply_enabled !== false,
  wake_message: server.wake_message || '',
  timezone: server.timezone || '',
  is_primary: !!server.is_primary
} : EMPTY_FORM);

function ServerForm({ server, onClose, onSaved }) {
  const { token } = useAuth();
  const [form, setForm] = useState(formFor(server));
  const [error, setError] = useState('');

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');

    // Parse the comma-separated ports field into a list of integers.
    const ports = form.ports
      .split(',')
      .map((p) => parseInt(p.trim(), 10))
      .filter((p) => !Number.isNaN(p));

    if (!server && !form.name.trim()) {
      setError('Server name is required');
      return;
    }
    if (ports.length === 0) {
      setError('At least one valid port is required');
      return;
    }

    // Blank reads as 0 ("never sleep on its own"), the same as typing it.
    const idleRaw = form.idle_sleep_seconds.trim();
    const idleSleep = idleRaw === '' ? 0 : Number(idleRaw);
    if (!Number.isInteger(idleSleep) || idleSleep < 0) {
      setError('Idle sleep must be a whole number of seconds, or 0 to disable it');
      return;
    }
    // Mirrors the API's floor: the roster is only refreshed every 30s, so a
    // shorter timeout could sleep on a player who has not been seen yet.
    if (idleSleep > 0 && idleSleep < 120) {
      setError('Idle sleep must be at least 120 seconds, or 0 to disable it');
      return;
    }

    // Same rules as the API: the client splits the text on "##", and it is
    // shown on one connect screen, so no control characters either.
    const wakeMessage = form.wake_message.trim();
    if (wakeMessage.length > WAKE_MESSAGE_MAX) {
      setError(`The wake message must be at most ${WAKE_MESSAGE_MAX} characters`);
      return;
    }
    if (wakeMessage.includes('##') || /[\u0000-\u001f\u007f]/.test(wakeMessage)) {
      setError('The wake message may not contain "##" or control characters');
      return;
    }

    // The name is fixed after creation, so it is never sent on update.
    const payload = {
      hostname: form.hostname.trim(),
      description: form.description.trim(),
      ports,
      default_state: form.default_state,
      idle_sleep_seconds: idleSleep,
      wake_reply_enabled: form.wake_reply_enabled,
      wake_message: wakeMessage || null,
      timezone: form.timezone.trim(),
      is_primary: form.is_primary
    };

    try {
      const data = server
        ? await api.admin.servers.update(token, server.id, payload)
        : await api.admin.servers.create(token, { ...payload, name: form.name.trim() });
      onSaved(data.server);
    } catch (err) {
      console.error('Save server error:', err);
      setError(err.message || 'Failed to save server');
    }
  };

  return (
    <div
      className="modal show d-block"
      style={{ backgroundColor: 'rgba(0,0,0,0.5)' }}
      onClick={onClose}
    >
      <div
        className="modal-dialog modal-dialog-centered modal-lg"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-content">
          <div className="modal-header">
            <h5 className="modal-title font-display">
              {server ? `Edit ${server.name}` : 'Add Server'}
            </h5>
            <button type="button" className="btn-close" onClick={onClose}></button>
          </div>
          <form onSubmit={handleSubmit}>
            <div className="modal-body">
              {error && <div className="alert alert-danger py-2">{error}</div>}

              <div className="mb-3">
                <label className="form-label text-body-secondary">Name</label>
                <input
                  type="text"
                  className="form-control"
                  placeholder="zomboid_server"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  disabled={!!server}
                  required={!server}
                />
                {server && (
                  <div className="form-text">The server name cannot be changed after creation.</div>
                )}
              </div>

              <div className="mb-3">
                <label className="form-label text-body-secondary">Hostname (domain or IP)</label>
                <input
                  type="text"
                  className="form-control"
                  placeholder="play.example.com"
                  value={form.hostname}
                  onChange={(e) => setForm({ ...form, hostname: e.target.value })}
                />
                <div className="form-text">Shown to players as the address to connect to.</div>
              </div>

              <div className="mb-3">
                <label className="form-label text-body-secondary">Description</label>
                <textarea
                  className="form-control"
                  rows="3"
                  placeholder="A short description shown on the public servers page."
                  value={form.description}
                  onChange={(e) => setForm({ ...form, description: e.target.value })}
                ></textarea>
              </div>

              <div className="row g-2">
                <div className="col-md-8">
                  <label className="form-label text-body-secondary">Ports (comma-separated)</label>
                  <input
                    type="text"
                    className="form-control"
                    placeholder="16261, 16262"
                    value={form.ports}
                    onChange={(e) => setForm({ ...form, ports: e.target.value })}
                  />
                  <div className="form-text">The game's DefaultPort, then its UDPPort - passed to it at launch, and what a sleeping server listens on.</div>
                </div>
                <div className="col-md-4">
                  <label className="form-label text-body-secondary">Default state</label>
                  <select
                    className="form-select"
                    value={form.default_state}
                    onChange={(e) => setForm({ ...form, default_state: e.target.value })}
                  >
                    <option value="stopped">stopped</option>
                    <option value="sleeping">sleeping</option>
                    <option value="running">running</option>
                  </select>
                  <div className="form-text">Applied when the manager starts. Live start/stop is not saved here.</div>
                </div>
              </div>

              <div className="mt-3">
                <label className="form-label text-body-secondary">
                  Sleep when empty (seconds)
                </label>
                <input
                  type="number"
                  min="0"
                  step="1"
                  className="form-control"
                  placeholder="0"
                  value={form.idle_sleep_seconds}
                  onChange={(e) => setForm({ ...form, idle_sleep_seconds: e.target.value })}
                />
                <div className="form-text">
                  How long the server may run with nobody online before it is put
                  to sleep and can be woken again by a connection. The countdown
                  only starts once the world has finished loading, and resets the
                  moment anyone joins. 0 disables it — the server stays up until
                  somebody stops it. Minimum 120 seconds, because the player list
                  is only refreshed every 30.
                </div>
              </div>

              <div className="mt-3">
                <div className="form-check form-switch">
                  <input
                    className="form-check-input"
                    type="checkbox"
                    id="wake-reply-enabled"
                    checked={form.wake_reply_enabled}
                    onChange={(e) => setForm({ ...form, wake_reply_enabled: e.target.checked })}
                  />
                  <label className="form-check-label" htmlFor="wake-reply-enabled">
                    Tell players the server is waking up
                  </label>
                </div>
                <div className="form-text">
                  When a connection wakes a sleeping server, the player is turned
                  away with this message instead of a timeout, and the server
                  starts. Retries while it boots still get no answer. While this
                  is on, only a connection wakes the server, not browsing the
                  server list; turn it off if players who join through Steam
                  can't wake it.
                </div>
                {form.wake_reply_enabled && (
                  <>
                    <input
                      type="text"
                      className="form-control mt-2"
                      maxLength={WAKE_MESSAGE_MAX}
                      placeholder={DEFAULT_WAKE_MESSAGE}
                      value={form.wake_message}
                      onChange={(e) => setForm({ ...form, wake_message: e.target.value })}
                    />
                    <div className="form-text">
                      Blank uses the default. <code>{'{eta}'}</code> becomes how
                      long the last boot took, e.g. “about 2 minutes”.
                    </div>
                    <div className="mt-2 p-2 rounded bg-body-tertiary small">
                      <div className="text-body-secondary mb-1">The player sees:</div>
                      <div className="font-monospace text-body-secondary">UI_OnConnectFailed_</div>
                      <div className="font-monospace">{previewWakeMessage(form.wake_message)}</div>
                      <div className="form-text mt-1">
                        The game can only show its own translated messages, so free
                        text comes with that technical first line.
                      </div>
                    </div>
                  </>
                )}
              </div>

              <div className="mt-3">
                <label className="form-label text-body-secondary">Timezone (optional)</label>
                <input
                  type="text"
                  className="form-control"
                  placeholder="Europe/Athens"
                  value={form.timezone}
                  onChange={(e) => setForm({ ...form, timezone: e.target.value })}
                />
                <div className="form-text">
                  IANA name. Leave blank to use UTC.
                </div>
              </div>

              <div className="mt-3 form-check">
                <input
                  className="form-check-input"
                  type="checkbox"
                  id="server-is-primary"
                  checked={form.is_primary}
                  onChange={(e) => setForm({ ...form, is_primary: e.target.checked })}
                />
                <label className="form-check-label" htmlFor="server-is-primary">
                  Primary server
                </label>
                <div className="form-text">
                  The primary server's timezone decides when daily loot boxes
                  reset. Only one server can be primary — marking this one
                  unmarks any other.
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn btn-outline-secondary" onClick={onClose}>
                Cancel
              </button>
              <button type="submit" className="btn btn-danger">
                {server ? 'Save Changes' : 'Create Server'}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}

export default ServerForm;
