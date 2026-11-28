const byId = id => document.getElementById(id);
let token = sessionStorage.getItem('studio-session');
let page = 1;
const size = 8;
const say = text => { byId('status').textContent = text; };

async function api(path, method = 'GET', body) {
  const headers = {};
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/' + path, {method, headers, body: body && JSON.stringify(body)});
  if (response.status === 204) return;
  const value = await response.json();
  if (!response.ok) {
    if (response.status === 401 && token) setToken(null);
    throw Error(value.error?.message || 'Ошибка сервера');
  }
  return value;
}

function setToken(value) {
  token = value;
  if (value) sessionStorage.setItem('studio-session', value);
  else sessionStorage.removeItem('studio-session');
  byId('account').hidden = !!value;
  byId('profile').hidden = !value;
}

function node(tag, label) {
  const element = document.createElement(tag);
  element.textContent = label;
  return element;
}

function action(job) {
  return async event => {
    event?.preventDefault();
    try { await job(event); }
    catch (error) { say(error.message); }
  };
}

async function calendar() {
  const workshops = await api('workshops?page=' + page + '&size=' + size);
  const cards = byId('cards');
  cards.replaceChildren();
  byId('prev').disabled = page <= 1;
  byId('next').disabled = workshops.length < size;
  byId('calendar-note').textContent = workshops.length ? 'Страница ' + page :
    (page === 1 ? 'Пока нет занятий. Первое можно опубликовать из кабинета.' : 'Это конец афиши.');
  for (const item of workshops) {
    const card = node('article', '');
    card.className = 'card';
    const date = new Date(item.starts_at);
    const time = node('time', date.toLocaleString('ru-RU', {dateStyle:'long', timeStyle:'short'}));
    time.dateTime = item.starts_at;
    const book = node('button', 'Записаться');
    book.disabled = !item.free || date <= new Date();
    book.onclick = action(async () => {
      if (!token) { byId('account').scrollIntoView(); throw Error('Для записи войдите в кабинет'); }
      await api('workshops/' + item.id + '/bookings', 'POST');
      await refresh(); say('Место забронировано');
    });
    card.append(time, node('h3',item.title), node('p', 'Организатор · ' + item.host),
      node('p', 'Свободно мест: ' + item.free + ' из ' + item.capacity), book);
    cards.append(card);
  }
}

async function profile() {
  if (!token) return;
  const user = await api('me');
  byId('who').textContent = user.handle;
  const mine = byId('mine');
  mine.replaceChildren();
  if (!user.bookings.length) mine.append(node('li','Записей пока нет'));
  for (const booking of user.bookings) {
    const li = node('li', booking.title);
    const cancel = node('button','Отменить');
    cancel.onclick = action(async () => {
      await api('workshops/' + booking.workshop_id + '/bookings/me', 'DELETE');
      await refresh(); say('Запись отменена');
    });
    li.append(cancel); mine.append(li);
  }
  byId('notices').replaceChildren(...(user.notifications.length ?
    user.notifications.map(n => node('li', n.message)) : [node('li','Пока нет уведомлений')]));
}

async function refresh() { await Promise.all([calendar(), profile()]); }
byId('account').onsubmit = action(async event => {
  const data = Object.fromEntries(new FormData(event.target));
  if (event.submitter?.value === 'register') await api('members','POST',data);
  const session = await api('sessions','POST',data);
  setToken(session.token); event.target.reset(); await refresh(); say('Вы вошли в кабинет');
});
byId('create').onsubmit = action(async event => {
  const data = Object.fromEntries(new FormData(event.target));
  await api('workshops','POST',{title:data.title, starts_at:new Date(data.starts).toISOString(), capacity:Number(data.capacity)});
  event.target.reset(); page = 1; await refresh(); say('Занятие опубликовано');
});
byId('logout').onclick = action(async () => { await api('sessions/current','DELETE'); setToken(null); say('Вы вышли'); });
byId('refresh').onclick = action(profile);
byId('next').onclick = action(async () => { page++; await calendar(); });
byId('prev').onclick = action(async () => { page--; await calendar(); });
setToken(token);
action(refresh)();
