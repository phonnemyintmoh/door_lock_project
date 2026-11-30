/* Fingerprint additions only. Existing face/passcode event handlers stay untouched. */
(() => {
  const registration = location.pathname === '/register/fingerprint';
  const unlockPage = ['/door', '/passcode'].includes(location.pathname)
    && !(location.pathname === '/passcode' && new URLSearchParams(location.search).get('for') === 'register');
  document.querySelectorAll('a[href="/register/fingerprint"] .soon').forEach(el => {
    el.textContent = 'Reader required';
  });
  if (!registration && !unlockPage) return;
  const node = (tag, text, parent) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (parent) parent.append(el);
    return el;
  };
  let box;
  if (registration) {
    box = document.querySelector('[data-page="fingerprint"].home');
    if (!box) return;
    box.replaceChildren();
    node('h2', 'Fingerprint ID', box);
    node('p', 'Enroll a finger on the connected reader, then use it to check door access.', box);
  } else {
    box = node('section');
    box.style.cssText = 'max-width:620px;margin:20px auto;padding:24px;display:grid;gap:16px';
    const host = location.pathname === '/' ? document.getElementById('home')
      : location.pathname === '/passcode' ? document.querySelector('.passcode')
      : document.querySelector('main');
    (host || document.body).append(box);
    node('h2', 'Fingerprint unlock', box);
    node('p', 'Use the fingerprint reader attached to the door controller.', box);
  }
  const message = node('p', 'Check the reader connection before scanning.', box);
  message.setAttribute('role', 'status');
  message.setAttribute('aria-live', 'polite');
  const check = node('button', 'Check reader', box);
  check.type = 'button';
  const scan = node('button', 'Check fingerprint', box);
  scan.className = 'primary'; scan.type = 'button';
  const controls = [check, scan];
  const say = text => { message.textContent = text; };
  async function request(url, method = 'GET', body) {
    const response = await fetch(url, {
      method, credentials: 'same-origin',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body)
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) throw new Error('Registration locked. Enter your passcode again.');
      throw new Error(typeof data.detail === 'string' ? data.detail : 'The server could not complete this operation.');
    }
    return data;
  }
  let working = false;
  async function act(label, action) {
    if (working) return;
    working = true;
    controls.forEach(el => { el.disabled = true; });
    say(label);
    let polling = false;
    const timer = setInterval(async () => {
      if (polling) return;
      polling = true;
      try { const s = await request('/fingerprint/status'); if (s.busy) say(s.message); }
      catch { /* the main request reports communication errors */ }
      finally { polling = false; }
    }, 1500);
    try { await action(); }
    catch (error) { say(error.message || 'Cannot reach the server.'); }
    finally {
      clearInterval(timer); working = false;
      controls.forEach(el => { el.disabled = false; });
    }
  }
  check.onclick = () => act('Checking reader…', async () => {
    const status = await request('/fingerprint/status'); say(status.message);
  });
  scan.onclick = () => act('Place your finger on the reader…', async () => {
    const result = await request('/fingerprint/verify', 'POST');
    say(result.result === 'granted' ? `Access granted${result.name ? ' — ' + result.name : ''}.`
      : 'Access denied — ' + (result.reason || 'unknown').replaceAll('_', ' ') + '.');
  });
  if (!registration) return;
  const form = node('form', '', box);
  form.className = 'tab';
  const userLabel = node('label', 'Person', form);
  const user = node('select', '', userLabel);
  node('option', 'New person', user).value = '';
  const nameLabel = node('label', 'Name for a new person', form);
  const name = node('input', '', nameLabel);
  name.type = 'text'; name.maxLength = 120; name.autocomplete = 'name';
  user.onchange = () => { nameLabel.hidden = !!user.value; };
  const enroll = node('button', 'Enroll fingerprint', form);
  enroll.className = 'primary'; enroll.type = 'submit';
  controls.push(user, name, enroll);
  const listTitle = node('h3', 'Registered fingerprints', box);
  const listMessage = node('p', '', box);
  listMessage.setAttribute('role', 'status');
  const list = node('ul', '', box);
  list.style.cssText = 'padding:0;list-style:none;width:100%';
  async function loadUsers() {
    const users = await request('/users');
    const selected = user.value;
    user.replaceChildren(); node('option', 'New person', user).value = '';
    users.forEach(u => { node('option', `${u.name} (#${u.id})`, user).value = String(u.id); });
    if ([...user.options].some(o => o.value === selected)) user.value = selected;
    user.onchange();
  }
  async function loadTemplates() {
    const rows = await request('/fingerprints');
    list.replaceChildren();
    listMessage.textContent = rows.length ? '' : 'No fingerprints enrolled yet.';
    rows.forEach(row => {
      const li = node('li', '', list);
      li.style.cssText = 'padding:12px 0;display:flex;gap:12px;justify-content:space-between;align-items:center';
      const description = `${row.name || 'Incomplete enrollment'} · slot ${row.slot} · ${row.state}`
        + (row.is_active === 0 ? ' · user disabled' : '');
      node('span', description, li);
      const remove = node('button', 'Remove', li); remove.type = 'button';
      remove.onclick = () => {
        if (!confirm('Remove this fingerprint from the reader and database mapping?')) return;
        act('Removing fingerprint…', async () => {
          remove.disabled = true;
          try { await request(`/fingerprints/${row.id}`, 'DELETE'); say('Fingerprint removed.'); }
          finally { remove.disabled = false; await loadTemplates(); }
        });
      };
    });
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!user.value && !name.value.trim()) { say('Enter a name or choose an existing person.'); name.focus(); return; }
    act('Place your finger on the reader and follow the prompts…', async () => {
      try {
        const result = await request('/fingerprint/enroll', 'POST', {
          name: name.value.trim(), user_id: user.value ? Number(user.value) : null
        });
        say(`Fingerprint enrolled for ${result.name}.`); name.value = '';
        await loadUsers();
      } finally { await loadTemplates(); }
    });
  };
  Promise.all([loadUsers(), loadTemplates()]).catch(error => say(error.message));
})();
