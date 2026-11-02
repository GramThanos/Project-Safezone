// Admin › Push Notifications: whether crate reminders can arrive, and a test.
//
// A reminder has to clear several gates - the relay, a contact Apple accepts,
// the job being on, the time window, a live session, an unclaimed crate - and
// a missing notification says nothing about which one stopped it. This page
// lays them out, and sends a push right now to chosen devices, past every gate
// but delivery itself. Pushes carry no text of their own (see `public/sw.js`),
// so a test shows the crate reminder's words.
import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';
import api from '../../services/api';
import NotificationSettings from '../../components/NotificationSettings';
import { Spinner } from './helpers';
import { formatDateTime } from '../../utils/dates';

const fmt = (ts) => formatDateTime(ts, '—');

// One gate: a tick or a cross, and what to do about a cross.
function Check({ ok, warn = false, title, children }) {
  const icon = ok ? 'check-circle-fill text-success' : warn ? 'exclamation-triangle-fill text-warning' : 'x-circle-fill text-danger';
  return (
    <li className="list-group-item d-flex gap-3 align-items-start">
      <i className={`bi bi-${icon} fs-5`} aria-hidden="true"></i>
      <div className="flex-grow-1" style={{ minWidth: 0 }}>
        <div className="fw-semibold">{title}</div>
        <div className="small text-body-secondary text-break">{children}</div>
      </div>
    </li>
  );
}

const RESULT_BADGE = { ok: 'success', gone: 'secondary', invalid: 'secondary', failed: 'danger', unsent: 'warning' };
const RESULT_TEXT = {
  ok: 'Accepted by the push service',
  gone: 'Device unsubscribed - removed',
  invalid: 'Not a push service - removed',
  failed: 'Refused',
  unsent: 'Never left the game-server'
};

function Push() {
  const { token, user } = useAuth();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState('');
  const [busy, setBusy] = useState(false);
  const [results, setResults] = useState(null);

  const load = useCallback(async (username = '') => {
    setError('');
    try {
      setData(await api.admin.push.overview(token, username));
    } catch (err) {
      console.error('Load push overview error:', err);
      setError(err.message || 'Failed to load push notifications');
    }
    setLoading(false);
  }, [token]);

  useEffect(() => { load(); }, [load]);

  const test = async (ids = null) => {
    if (ids) {
      const others = data.devices.filter((d) => ids.includes(d.id) && d.user_id !== user?.id);
      if (others.length && !window.confirm(
        `This rings ${others.map((d) => d.username).join(', ')}'s device with the crate reminder. Send it?`
      )) return;
    }
    setBusy(true);
    setError('');
    setResults(null);
    try {
      setResults(await api.admin.push.test(token, ids));
      load(filter);
    } catch (err) {
      console.error('Push test error:', err);
      setError(err.message || 'The test could not be sent');
    }
    setBusy(false);
  };

  if (loading) return <Spinner />;
  if (!data) return error ? <div className="alert alert-danger">{error}</div> : null;

  const { relay, contact, reminder, counts, devices } = data;
  const job = reminder.job;
  const mine = devices.filter((d) => d.user_id === user?.id);
  const byId = Object.fromEntries(devices.map((d) => [d.id, d]));

  return (
    <>
      <h4 className="font-display mb-1">Push Notifications</h4>
      <p className="text-body-secondary">
        Players who turn on crate reminders get one browser notification a day if
        their crate is still unclaimed at the reminder time. Each check below is
        something that has to hold for one to arrive.
      </p>

      {error && <div className="alert alert-danger" role="alert">{error}</div>}

      <div className="card mb-4">
        <ul className="list-group list-group-flush">
          <Check ok={relay.reachable} title="Push relay">
            {relay.reachable
              ? 'The game-server holds the signing key and will send.'
              : 'The game-server did not answer, so nothing can be sent or subscribed to.'}
          </Check>
          <Check ok={contact.subject && !contact.local} warn={contact.local} title="Contact address">
            {contact.subject ? <code>{contact.subject}</code> : 'Unknown'}
            {' '}
            {contact.source === 'site' && '(the public site address).'}
            {contact.source === 'mail' && '(the mail From address).'}
            {contact.source === 'game-server' && '(the game-server\'s PUSH_SUBJECT).'}
            {contact.local && (
              <div className="mt-1 text-danger">
                Apple refuses a local address, so iPhones, iPads and Macs get nothing
                (403 BadJwtToken). Set an https <Link to="/admin/settings">Public site address</Link> or
                a mail From address on a real domain, or PUSH_SUBJECT on the game-server.
              </div>
            )}
          </Check>
          <Check ok={Boolean(job?.enabled)} title="Reminder job">
            {!job && 'The scheduler has not registered it yet - is the scheduler running?'}
            {job && !job.enabled && <>Switched off. Turn on <code>crate_reminder</code> in <Link to="/admin/jobs">Scheduled Jobs</Link>.</>}
            {job?.enabled && <>On, every {Math.round(job.interval_seconds / 60)} min. Last run {fmt(job.last_run_at)}.</>}
            {job?.last_result && <div className="mt-1"><code className="text-break">{job.last_result}</code></div>}
          </Check>
          <Check ok={reminder.valid_time && reminder.due_now} warn={reminder.valid_time}
                 title={reminder.due_now ? 'Sending window: open now' : 'Sending window: closed now'}>
            {reminder.valid_time
              ? <>Reminders go out from {reminder.time} for {reminder.window_hours} hours,
                  {' '}in {reminder.timezone} (it is {reminder.now} there now). Outside that window the job does nothing.</>
              : <>The reminder time is not a valid HH:MM; fix it in <Link to="/admin/settings">Settings</Link>.</>}
          </Check>
          <Check ok={counts.waiting > 0} warn={counts.waiting === 0} title="Who would be reminded">
            {counts.devices} device(s) subscribed, {counts.live} on a live sign-in.
            {' '}{counts.waiting} of those have an unclaimed crate and have not been reminded today.
            {' '}A player who already claimed today's crate is never reminded.
          </Check>
        </ul>
      </div>

      <h5 className="font-display">Test a device</h5>
      <p className="text-body-secondary small">
        Sends one push now, whatever the time, the job or the crate - only delivery
        is tested. The device shows the crate reminder, since pushes carry no text of
        their own. "Accepted" means the browser vendor took it; if nothing appears
        then, look at the device: notifications for the site or the browser may be
        off, or the phone in a focus mode.
      </p>

      <div className="row g-3 mb-3">
        <div className="col-lg-6">
          <NotificationSettings testing />
        </div>
        <div className="col-lg-6">
          <div className="card h-100">
            <div className="card-body">
              <p className="mb-3">
                You have {mine.length} device(s) with reminders on.
                {' '}Turn them on here, on each device you want to try, then send.
              </p>
              <button className="btn btn-primary" onClick={() => test()} disabled={busy || !relay.reachable}>
                {busy ? 'Sending…' : 'Send a test to my devices'}
              </button>
            </div>
          </div>
        </div>
      </div>

      {results && (
        <div className="card mb-4">
          <div className="card-header">
            Test sent: {results.delivered} of {results.results.length} accepted
            {results.removed > 0 && `, ${results.removed} dead device(s) removed`}
          </div>
          <ul className="list-group list-group-flush">
            {results.results.map((r) => (
              <li className="list-group-item small" key={r.id}>
                <span className={`badge text-bg-${RESULT_BADGE[r.result] || 'secondary'} me-2`}>{r.result}</span>
                {byId[r.id]?.username || `device ${r.id}`} · {r.service}
                {' - '}{RESULT_TEXT[r.result] || r.result}
                {r.status && ` (${r.status})`}
                {r.reason && <>: <code>{r.reason}</code></>}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="d-flex justify-content-between align-items-end gap-3 flex-wrap mb-2">
        <h5 className="font-display m-0">Devices</h5>
        <form className="d-flex gap-2" onSubmit={(e) => { e.preventDefault(); load(filter.trim()); }}>
          <input className="form-control form-control-sm" placeholder="Username" value={filter}
                 onChange={(e) => setFilter(e.target.value)} aria-label="Filter by username" />
          <button className="btn btn-sm btn-outline-secondary" type="submit">Filter</button>
        </form>
      </div>
      {devices.length === 0 ? (
        <div className="card"><div className="card-body text-body-secondary">No devices.</div></div>
      ) : (
        <div className="table-responsive">
          <table className="table table-sm align-middle">
            <thead>
              <tr>
                <th>Account</th>
                <th>Push service</th>
                <th>Sign-in</th>
                <th>Last delivered</th>
                <th>Reminded</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {devices.map((d) => (
                <tr key={d.id}>
                  <td>
                    {d.username}
                    {d.banned && <span className="badge text-bg-secondary ms-1">banned</span>}
                  </td>
                  <td className="small">{d.service}</td>
                  <td className="small">
                    {d.live
                      ? <>until {fmt(d.session_expires_at)}</>
                      : <span className="text-danger">ended - not reminded until they sign in again</span>}
                  </td>
                  <td className="small">{fmt(d.last_sent_at)}</td>
                  <td className="small">{fmt(d.reminded_at)}</td>
                  <td className="text-end">
                    <button className="btn btn-sm btn-outline-secondary" disabled={busy}
                            onClick={() => test([d.id])}>
                      Test
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {devices.length >= data.limit && (
            <p className="small text-body-secondary">Showing the newest {data.limit}. Filter by username to find others.</p>
          )}
        </div>
      )}
    </>
  );
}

export default Push;
