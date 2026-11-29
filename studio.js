const byId = id => document.getElementById(id);
const size = 8;
const dayFormat = new Intl.DateTimeFormat('ru', { day: 'numeric' });
const monthFormat = new Intl.DateTimeFormat('ru', { month: 'short' });
const timeFormat = new Intl.DateTimeFormat('ru', { hour: '2-digit', minute: '2-digit' });
const fullDate = new Intl.DateTimeFormat('ru', { dateStyle: 'long', timeStyle: 'short' });
let token = sessionStorage.getItem('studio-session');
let page = 1;
let calendarRequest = 0;
let bookings = new Set();

function say(message, error = false) {
  byId('status').dataset.error = String(error);
  byId('status').textContent = message;
}

async function request(path, method = 'GET', body) {
  const session = token;
  const headers = {};
  if (session) headers.Authorization = 'Bearer ' + session;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/' + path, { method, headers, body: JSON.stringify(body) });
  if (!response.ok) {
    if (response.status === 401 && session && session === token) setToken(null);
    const problem = await response.json().catch(() => ({}));
    throw Error(problem.error?.message || 'Не удалось выполнить запрос (HTTP ' + response.status + ')');
  }
  return response;
}

function setToken(value) {
  token = value;
  if (value) sessionStorage.setItem('studio-session', value);
  else sessionStorage.removeItem('studio-session');
  bookings = new Set();
  byId('who').textContent = '';
  byId('mine').replaceChildren();
  byId('notices').replaceChildren();
  byId('account').hidden = Boolean(value);
  byId('profile').hidden = !value;
  updateBookingButtons();
}

function node(tag, label, className) {
  const el = document.createElement(tag);
  el.textContent = label;
  if (className) el.className = className;
  return el;
}

function action(job) {
  return async event => {
    event.preventDefault();
    const control = event.submitter || event.currentTarget;
    if (control.dataset.pending) return;
    control.dataset.pending = 'true';
    control.setAttribute('aria-busy', 'true');
    try { await job(event); }
    catch (err) { say(err.message, true); }
    finally {
      delete control.dataset.pending;
      control.removeAttribute('aria-busy');
    }
  };
}

function updateBookingButtons() {
  for (const button of byId('cards').querySelectorAll('[data-workshop]')) {
    const booked = bookings.has(button.dataset.workshop);
    button.textContent = booked ? 'Вы записаны' : button.dataset.closed || 'Записаться';
    button.disabled = booked || Boolean(button.dataset.closed);
  }
}

function workshopCard(item) {
  const card = node('article', '', 'card');
  const start = new Date(item.starts_at);
  const date = node('time', '', 'date');
  date.dateTime = item.starts_at;
  date.setAttribute('aria-label', fullDate.format(start));
  date.append(node('span', dayFormat.format(start), 'day'), node('span', monthFormat.format(start), 'month'));
  const info = node('div', '', 'card-info');
  info.append(node('span', start.getFullYear() + ' · ' + timeFormat.format(start), 'meta'),
    node('h3', item.title), node('p', 'Ведёт ' + item.host, 'host'));
  const booking = node('div', '', 'booking');
  const button = node('button', 'Записаться');
  button.type = 'button';
  button.dataset.workshop = item.id;
  button.dataset.closed = start <= new Date() ? 'Запись закрыта' : item.free === 0 ? 'Мест нет' : '';
  button.onclick = action(async () => {
    if (!token) {
      byId('account').elements.handle.focus();
      say('Войдите в кабинет, чтобы записаться.');
      return;
    }
    try { await request('workshops/' + item.id + '/bookings', 'POST'); }
    catch (err) { await refresh(); throw err; }
    await refresh();
    say('Место забронировано. Занятие появилось в ваших записях.');
  });
  booking.append(node('span', 'Свободно ' + item.free + ' из ' + item.capacity, 'places'), button);
  card.append(date, info, booking);
  return card;
}

async function calendar(target = page) {
  const turn = ++calendarRequest;
  try {
    const response = await request('workshops?page=' + target + '&size=' + size);
    const items = await response.json();
    if (turn !== calendarRequest) return;
    if (target > 1 && !items.length) return calendar(target - 1);
    page = target;
    const hasNext = response.headers.has('Link');
    byId('cards').replaceChildren(...items.map(workshopCard));
    updateBookingButtons();
    byId('prev').disabled = page === 1;
    byId('next').disabled = !hasNext;
    byId('pager').hidden = page === 1 && !hasNext;
    byId('page-label').textContent = items.length ? 'Страница ' + page : '';
    byId('calendar-note').textContent = items.length ? '' :
      'В расписании пока пусто. Первое занятие можно опубликовать из личного кабинета.';
  } catch (err) {
    if (turn === calendarRequest) byId('calendar-note').textContent = 'Не удалось загрузить расписание. Обновите страницу.';
    throw err;
  }
}

async function profile() {
  if (!token) return;
  const session = token;
  const user = await (await request('me')).json();
  if (token !== session) return;
  byId('who').textContent = user.handle;
  bookings = new Set(user.bookings.map(booking => booking.workshop_id));
  updateBookingButtons();
  const rows = user.bookings.map(booking => {
    const li = node('li', '');
    const cancel = node('button', 'Отменить', 'text-button');
    cancel.onclick = action(async () => {
      await request('workshops/' + booking.workshop_id + '/bookings/me', 'DELETE');
      await refresh();
      say('Запись отменена.');
    });
    li.append(node('span', booking.title), cancel);
    return li;
  });
  byId('mine').replaceChildren(...(rows.length ? rows : [node('li', 'Вы пока никуда не записаны.')]));
  const notices = user.notifications.map(n => node('li', n.message));
  byId('notices').replaceChildren(...(notices.length ? notices : [node('li', 'Уведомлений пока нет.')]));
}

function refresh(target = page) { return Promise.all([calendar(target), profile()]); }

byId('account').onsubmit = action(async event => {
  const form = event.target;
  const data = Object.fromEntries(new FormData(form));
  if (event.submitter?.value === 'register') await request('members', 'POST', data);
  const session = await (await request('sessions', 'POST', data)).json();
  setToken(session.token);
  form.reset();
  await refresh();
  say('Вы вошли в кабинет.');
});

byId('create').onsubmit = action(async event => {
  const form = event.target;
  const data = Object.fromEntries(new FormData(form));
  await request('workshops', 'POST', {
    title: data.title, starts_at: new Date(data.starts).toISOString(), capacity: Number(data.capacity)
  });
  form.reset();
  await refresh(1);
  say('Занятие опубликовано.');
});

byId('logout').onclick = action(async () => {
  await request('sessions/current', 'DELETE');
  setToken(null);
  say('Вы вышли из кабинета.');
});
byId('refresh').onclick = action(profile);
byId('next').onclick = action(() => calendar(page + 1));
byId('prev').onclick = action(() => calendar(Math.max(1, page - 1)));

setToken(token);
refresh().catch(err => say(err.message, true));
