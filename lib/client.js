/** DSH lazy client bundle. React is supplied by DSH's shared module table. */
window.__ModuleLoader__.load({
  id: 'mimi-desktop-pet',
  factory(require) {
    const React = require('react');
    const { createElement: h, useEffect, useId, useRef, useState, useSyncExternalStore } = React;
    const ID = 'mimi-desktop-pet';
    const KIND = 'mimi-companion';
    const CHANNEL = '/api';

    function createPanelModel(call, { intervalMs = 1000 } = {}) {
      let state = { loading: true, available: false, enabled: true, snapshot: null, busy: false, error: '', actionError: '', feedback: '' };
      let disposed = false;
      let polling = false;
      let sequence = 0;
      let accepted = 0;
      let navigationSeen = 0;
      let timer;
      const listeners = new Set();
      const controllers = new Set();
      const update = patch => {
        if (disposed) return;
        state = { ...state, ...patch };
        for (const listener of listeners) listener();
      };
      const request = async (endpoint, payload) => {
        const controller = new AbortController();
        controllers.add(controller);
        const deadline = setTimeout(() => controller.abort(), 10000);
        try {
          return await call(CHANNEL, `mimi-pet/${endpoint}`, payload, controller.signal);
        } catch {
          return { ok: false, error: { message: '暂时无法连接 DSH，请稍后重试。' } };
        } finally {
          clearTimeout(deadline);
          controllers.delete(controller);
        }
      };
      const refresh = async () => {
        if (disposed || polling || state.busy) return;
        polling = true;
        const seq = ++sequence;
        try {
          const result = await request('state', {});
          if (seq < accepted) return;
          accepted = seq;
          if (result.ok) update({ ...result.value, loading: false, error: '' });
          else update({ available: false, loading: false, error: result.error?.message || '状态同步失败。' });
        } finally { polling = false; }
      };
      const act = async (action, endpoint = 'action') => {
        if (disposed || state.busy) return false;
        const seq = ++sequence;
        // Invalidate any earlier poll as soon as an action begins.
        accepted = seq;
        update({ busy: true, feedback: '', error: '', actionError: '' });
        const result = await request(endpoint, endpoint === 'action' ? { id: crypto.randomUUID(), action } : {});
        if (disposed) return false;
        if (result.ok) {
          update({ ...(result.value.state || (endpoint === 'start' ? result.value : {})),
            busy: false, loading: false, feedback: result.value.message || '', error: '' });
        } else {
          update({ busy: false, actionError: result.error?.message || '操作未完成，请刷新状态后再试。' });
        }
        // The result already carries the latest state. Do not delay clearing a
        // submitted draft until after the user has started editing the next one.
        void refresh();
        return result.ok ? result.value : false;
      };
      return {
        getSnapshot: () => state,
        subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
        refresh,
        act,
        claimNavigation() {
          const nav = state.navigation;
          if (!nav?.revision || nav.revision <= navigationSeen) return null;
          navigationSeen = nav.revision;
          return nav;
        },
        start() {
          void refresh();
          timer = setInterval(() => {
            if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void refresh();
          }, intervalMs);
        },
        dispose() {
          disposed = true;
          clearInterval(timer);
          for (const controller of controllers) controller.abort();
          listeners.clear();
        },
      };
    }

    function localInput(date) {
      const pad = value => String(value).padStart(2, '0');
      return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
    }
    function reminderInput(seconds) {
      return localInput(new Date(seconds * 1000));
    }
    // Keep the exact timestamp behind quick choices, even though the
    // datetime control only displays minutes. Manual edits use local strings.
    function suggestedTime(minutes = 20, now = Date.now()) {
      return now + minutes * 60000;
    }
    // Submit only changed fields. datetime-local omits seconds and an overdue
    // reminder still needs to allow a text correction without rescheduling.
    function reminderDraft(editor, reminders, text, dueAt, now = Date.now()) {
      const current = editor && reminders.find(item => item.id === editor.id);
      if (editor && (!current || current.text !== editor.text || current.due_at !== editor.due_at)) {
        return { error: current ? '这条提醒已变更，请重新选择修改。' : '这条提醒已完成或取消，请退出修改。' };
      }
      const action = editor ? { op: 'reminder.update', id: editor.id } : { op: 'reminder.add' };
      if (!text.trim()) return {};
      if (!editor || text.trim() !== editor.text) action.text = text.trim();
      if (!editor || dueAt !== reminderInput(editor.due_at)) {
        if (!dueAt) return {};
        const date = new Date(dueAt);
        if (!Number.isFinite(date.getTime()) || (typeof dueAt === 'string' && localInput(date) !== dueAt)) {
          return { error: '请输入有效的本地时间。' };
        }
        if (date.getTime() <= now || date.getTime() > now + 366 * 86400000) {
          return { error: '请选择未来 366 天以内的提醒时间。' };
        }
        action.due_at = date.getTime() / 1000;
      }
      return action.text || action.due_at ? { action } : {};
    }
    function localDate(seconds) {
      return new Date(seconds * 1000).toLocaleString(undefined, {
        month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
      });
    }
    function remaining(focus, fallback = 25) {
      const seconds = focus ? Math.max(0, Math.ceil(focus.remaining_s)) : fallback * 60;
      return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
    }

    const CSS = `
.mimi-trigger{display:inline-flex;align-items:center;gap:6px;min-height:28px;padding:3px 7px;border:0;border-radius:6px;background:transparent;color:var(--dsw-alias-label-secondary,#536178);font:inherit;font-size:12px;cursor:pointer}
.mimi-trigger:hover{background:var(--dsw-alias-interactive-bg-hover,rgba(90,130,200,.1))}
.mimi-trigger:focus-visible,.mimi-companion :is(button,input):focus-visible{outline:2px solid var(--dsw-alias-state-business-primary,#5d81df);outline-offset:2px}
.mimi-trigger-count{padding:1px 5px;border-radius:8px;background:var(--dsw-alias-state-business-tertiary,#e7edfe);font-size:11px}
.mimi-companion{box-sizing:border-box;height:100%;min-height:0;overflow:auto;padding:20px 18px 28px;color:var(--dsw-alias-label-primary,#293448);font-family:inherit;font-size:13px;line-height:1.6}
.mimi-companion *{box-sizing:border-box}
.mimi-companion h2{font-size:16px;margin:0 0 4px;font-weight:600}
.mimi-companion h3{font-size:13px;margin:0 0 10px;font-weight:600}
.mimi-companion p{margin:4px 0 10px}
.mimi-companion .mimi-muted{color:var(--dsw-alias-label-tertiary,#788499);font-size:12px}
.mimi-companion .mimi-timer{margin:12px 0 2px;font-size:42px;line-height:1.2;font-variant-numeric:tabular-nums;font-weight:500;letter-spacing:1px;color:var(--dsw-alias-state-business-primary,#597bd1)}
.mimi-companion .mimi-progress{height:3px;border-radius:4px;background:var(--dsw-alias-border-l1,#e7eaf0);overflow:hidden;margin:12px 0 16px}
.mimi-companion .mimi-progress span{display:block;height:100%;background:var(--dsw-alias-state-business-primary,#597bd1);transition:width .2s}
.mimi-companion .mimi-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.mimi-companion button{min-height:32px;padding:5px 10px;border:1px solid var(--dsw-alias-border-l1,#dce2ec);border-radius:7px;background:transparent;color:inherit;font:inherit;font-size:12px;cursor:pointer}
.mimi-companion button:hover:not(:disabled){background:var(--dsw-alias-interactive-bg-hover,rgba(90,130,200,.08))}
.mimi-companion button:disabled{opacity:.45;cursor:default}
.mimi-companion button.mimi-primary{background:var(--dsw-alias-state-business-primary,#597bd1);border-color:transparent;color:white}
.mimi-companion button.mimi-primary:hover:not(:disabled){filter:brightness(1.06);background:var(--dsw-alias-state-business-primary,#597bd1)}
.mimi-companion input:not([type=checkbox]){width:100%;min-width:0;min-height:34px;padding:6px 9px;border:1px solid var(--dsw-alias-border-l1,#dce2ec);border-radius:7px;background:var(--dsw-alias-bg-layer-1,transparent);color:inherit;font:inherit;font-size:13px}
.mimi-companion .mimi-minutes{display:flex;align-items:center;gap:6px}
.mimi-companion .mimi-minutes input{width:68px}
.mimi-companion .mimi-quiet{display:flex;align-items:flex-start;gap:9px;margin:17px 0 0;cursor:pointer}
.mimi-companion .mimi-quiet input{accent-color:var(--dsw-alias-state-business-primary,#597bd1);margin:5px 0 0;width:15px;height:15px;flex:none}
.mimi-companion .mimi-section{border-top:1px solid var(--dsw-alias-border-l1,#e7eaf0);padding-top:17px;margin-top:18px}
.mimi-companion .mimi-command{display:flex;gap:8px;margin-top:8px}
.mimi-companion .mimi-command button{flex:none}
.mimi-companion .mimi-tabs{display:flex;gap:5px;margin-bottom:14px;flex-wrap:wrap}
.mimi-companion .mimi-tabs button{border-color:transparent;color:var(--dsw-alias-label-tertiary,#788499)}
.mimi-companion .mimi-tabs button[aria-selected=true]{background:var(--dsw-alias-state-business-tertiary,rgba(90,130,200,.1));color:var(--dsw-alias-state-business-primary,#597bd1)}
.mimi-companion form.mimi-reminder-form{display:grid;gap:9px;margin:12px 0 16px}
.mimi-companion form.mimi-reminder-form label{display:grid;gap:4px;color:var(--dsw-alias-label-secondary,#536178);font-size:12px}
.mimi-companion ul{list-style:none;margin:0;padding:0}
.mimi-companion li{padding:12px 0;border-top:1px solid var(--dsw-alias-border-l1,#e7eaf0);overflow-wrap:anywhere}
.mimi-companion .mimi-item-text{font-weight:500;margin:2px 0 8px;white-space:pre-wrap}
.mimi-companion .mimi-item-actions{gap:5px}
.mimi-companion .mimi-item-actions button{padding:3px 8px;min-height:28px}
.mimi-companion .mimi-due{color:var(--dsw-alias-state-warn-label,#ad752f)}
.mimi-companion .mimi-empty{padding:20px 0;text-align:center;color:var(--dsw-alias-label-tertiary,#788499)}
.mimi-companion .mimi-feedback{margin:12px 0 0;padding:8px 10px;border-radius:7px;background:var(--dsw-alias-state-business-tertiary,rgba(90,130,200,.08));overflow-wrap:anywhere}
.mimi-companion .mimi-error{color:var(--dsw-alias-state-warn-label,#ad752f)}
`;

    function apply(ctx) {
      const model = createPanelModel((...args) => ctx.connection.rpc.call(...args));
      // ctx.sidebarRight.openTab throws ("no session surface is mounted") when
      // no Session is on screen. Both call sites below run inside React (an
      // effect and a click handler), where a throw would escape into the slot
      // error boundary and take mimi's whole header entry down with it.
      const openTab = options => {
        try {
          const mounted = ctx.sidebarRight?.mounted;
          if (mounted && typeof mounted.getSnapshot === 'function' && !mounted.getSnapshot()) return false;
          ctx.sidebarRight.openTab(KIND, options);
          return true;
        } catch {
          return false;
        }
      };
      ctx.effect(() => {
        const style = document.createElement('style');
        style.dataset.plugin = ID;
        style.dataset.pluginCss = `${ID}/companion`;
        style.textContent = CSS;
        document.head.appendChild(style);
        model.start();
        const visible = () => { if (document.visibilityState === 'visible') void model.refresh(); };
        document.addEventListener('visibilitychange', visible);
        return () => {
          model.dispose();
          document.removeEventListener('visibilitychange', visible);
          style.remove();
        };
      }, 'mimi-pet: companion client state');

      function HeaderAction() {
        const state = useSyncExternalStore(model.subscribe, model.getSnapshot);
        const focus = state.snapshot?.focus;
        const due = state.snapshot?.reminders?.filter(item => item.status === 'due').length || 0;
        useEffect(() => {
          if (document.visibilityState === 'hidden') return;
          const navigation = model.claimNavigation();
          if (navigation) openTab({ params: { section: navigation.section } });
        }, [state.navigation?.revision]);
        if (!state.enabled) return null;
        // panelEnabled=false：进度改由桌面任务条承载，DSH 侧不再放入口。
        if (state.panel_enabled === false) return null;
        return h('button', { type: 'button', className: 'mimi-trigger', 'aria-label': 'Mimi 专注与提醒',
          title: '在 DSH 中管理专注与提醒', onClick: () => openTab() },
        h('span', { 'aria-hidden': true }, '◷'), 'Mimi',
        state.available && focus?.status === 'running' ? h('span', null, remaining(focus)) : null,
        state.available && due ? h('span', { className: 'mimi-trigger-count', 'aria-label': `${due} 条提醒到期` }, due) : null);
      }

      function CompanionBody(props) {
        const state = useSyncExternalStore(model.subscribe, model.getSnapshot);
        const info = props.useTabInfo();
        const [minutes, setMinutes] = useState(null);
        const [section, setSection] = useState('reminders');
        const [command, setCommand] = useState('');
        const [editor, setEditor] = useState(null);
        const [text, setText] = useState('');
        const [dueAt, setDueAt] = useState(() => suggestedTime());
        const textRef = useRef(null);
        const sectionId = useId();
        const snapshot = state.snapshot;
        const expansion = snapshot?.expansion || null;
        const outfits = snapshot?.outfits || null;
        const currentStep = expansion?.task?.steps?.find(step => !step.done);
        const [quickNote, setQuickNote] = useState('');
        const focus = state.available ? snapshot?.focus : null;
        const running = focus?.status === 'running';
        const paused = focus?.status === 'paused';
        const active = running || paused;
        const disabled = state.busy || !state.available || !state.enabled;
        const valueMinutes = minutes === null ? String(snapshot?.default_minutes || state.default_minutes || 25) : minutes;
        const reminders = snapshot?.reminders || [];
        const notices = snapshot?.notices || [];
        const draft = reminderDraft(editor, reminders, text, dueAt);
        const validMinutes = Number.isInteger(Number(valueMinutes)) && Number(valueMinutes) >= 1 && Number(valueMinutes) <= 240;
        const timer = focus?.status === 'cancelled' ? null : focus;
        const progress = timer ? Math.round(100 * (1 - timer.remaining_s / timer.total_s)) : 0;

        useEffect(() => {
          const target = info.tab.navigation.params?.section;
          if (target === 'reminders' || target === 'notices') setSection(target);
        }, [info.tab.navigation.revision]);

        const run = async action => {
          const result = await model.act(action);
          if (result?.section) setSection(result.section);
          return result;
        };
        const resetEditor = () => { setEditor(null); setText(''); setDueAt(suggestedTime()); };
        const edit = item => {
          setEditor(item); setText(item.text); setDueAt(reminderInput(item.due_at));
          // Focus moves only in response to the user's Edit click.
          requestAnimationFrame(() => textRef.current?.focus());
        };
        const saveReminder = async event => {
          event.preventDefault();
          if (draft.action && await run(draft.action)) resetEditor();
        };
        const button = (label, action, unavailable = false, primary = false, extra = {}) => h('button', {
          type: 'button', disabled: disabled || unavailable, className: primary ? 'mimi-primary' : '',
          onClick: () => { void run(action); }, ...extra,
        }, label);

        return h('div', { className: 'mimi-companion', 'aria-label': 'Mimi 专注与提醒面板' },
          h('h2', null, '专注陪伴'),
          h('p', { className: 'mimi-muted' }, '陪你把眼前的一件事做好。'),
          state.loading ? h('p', { role: 'status' }, '正在连接 Mimi…') : null,
          !state.enabled ? h('p', { className: 'mimi-muted' }, '请在 DSH 的 mimi-pet 设置中启用专注与提醒，再重启插件。') : null,
          !state.available && !state.loading ? h('div', null,
            h('p', { className: 'mimi-muted', role: 'status' }, state.message || 'Mimi 暂未就绪。'),
            state.pet_enabled && ['stopped', 'error'].includes(state.phase)
              ? h('button', { type: 'button', disabled: state.busy, onClick: () => { void model.act(null, 'start'); } }, '启动 Mimi') : null,
          ) : null,
          h('div', { className: 'mimi-timer', 'aria-label': '剩余时间' },
            !state.available || (!timer && !validMinutes) ? '––:––' : remaining(timer, Number(valueMinutes))),
          h('p', { className: 'mimi-muted' }, state.available ? snapshot?.status_text || '准备好就开始吧。' : null),
          h('div', { className: 'mimi-progress', role: 'progressbar', 'aria-label': '专注进度',
            'aria-valuemin': 0, 'aria-valuemax': 100,
            'aria-valuenow': progress },
          h('span', { style: { width: `${progress}%` } })),
          h('div', { className: 'mimi-row' },
            !active ? h('label', { className: 'mimi-minutes' },
              h('input', { type: 'number', min: 1, max: 240, step: 1, value: valueMinutes, disabled,
                'aria-label': '专注时长（分钟）', 'aria-invalid': !validMinutes,
                onChange: event => setMinutes(event.target.value) }), '分钟') : null,
            !active ? button('开始专注', { op: 'focus.start', minutes: Number(valueMinutes) }, !validMinutes || snapshot?.system_blocked, true) : null,
            running ? button('暂停', { op: 'focus.pause' }, false, true) : null,
            paused ? button('继续', { op: 'focus.resume' }, snapshot?.system_blocked, true) : null,
            active ? button('取消计时', { op: 'focus.cancel' }) : null,
            !active ? button('休息 5 分钟', { op: 'focus.break', minutes: 5 }, snapshot?.system_blocked) : null,
            focus?.status === 'finished' ? button('结束本次计时', { op: 'focus.dismiss' }) : null,
          ),
          !active && !validMinutes ? h('p', { className: 'mimi-error', role: 'alert' }, '专注时长请填写 1–240 的整数分钟。') : null,
          paused ? h('p', { className: 'mimi-muted' }, focus.pause_reason) : null,
          h('label', { className: 'mimi-quiet' },
            h('input', { type: 'checkbox', checked: snapshot?.quiet || false, disabled,
              onChange: event => { void run({ op: 'quiet.set', enabled: event.target.checked }); } }),
            h('span', null, '勿扰', h('div', { className: 'mimi-muted' }, '减少走动和工具提示；提醒保留在列表。'))),
          h('p', { className: 'mimi-muted' }, '锁屏或休眠会暂停计时；回来后手动继续。'),
          state.feedback ? h('p', { className: 'mimi-feedback', role: 'status' }, state.feedback) : null,
          state.error ? h('p', { className: 'mimi-feedback mimi-error', role: 'alert' }, state.error) : null,
          state.actionError ? h('p', { className: 'mimi-feedback mimi-error', role: 'alert' }, state.actionError) : null,
          snapshot?.storage_error ? h('p', { className: 'mimi-error', role: 'alert' }, snapshot.storage_error) : null,
          h('section', { className: 'mimi-section' },
            h('h3', null, '一句话安排'),
            h('p', { className: 'mimi-muted' }, '试试“专注半小时”或“明天下午三点半提醒我开会”。'),
            h('form', { className: 'mimi-command', onSubmit: async event => {
              event.preventDefault();
              if (await run({ op: 'command', text: command })) setCommand('');
            } },
            h('input', { type: 'text', value: command, maxLength: 300, required: true, disabled,
              'aria-label': '专注与提醒指令', placeholder: '20 分钟后提醒我喝水',
              onChange: event => setCommand(event.target.value) }),
            h('button', { type: 'submit', disabled: disabled || !command.trim() }, '确定')),
          ),
          h('section', { className: 'mimi-section' },
            h('div', { className: 'mimi-tabs', role: 'tablist', 'aria-label': '提醒与通知' },
              ...[['reminders', `待处理 ${reminders.length}`], ['notices', `最近通知 ${notices.length}`]].map(([key, label]) =>
                h('button', { key, type: 'button', role: 'tab', id: `${sectionId}-${key}-tab`,
                  'aria-selected': section === key, 'aria-controls': `${sectionId}-${key}`,
                  onClick: () => setSection(key) }, label))),
            section === 'reminders' ? h('div', { role: 'tabpanel', id: `${sectionId}-reminders`, 'aria-labelledby': `${sectionId}-reminders-tab` },
              h('form', { className: 'mimi-reminder-form', onSubmit: saveReminder },
                h('label', null, editor ? '修改提醒事项' : '提醒事项',
                  h('input', { ref: textRef, type: 'text', maxLength: 200, required: true, value: text,
                    disabled, placeholder: '例如：喝水、站起来走走', onChange: event => setText(event.target.value) })),
                h('label', null, '提醒时间（本地）',
                  h('input', { type: 'datetime-local', required: true, disabled,
                    value: typeof dueAt === 'number' ? localInput(new Date(dueAt)) : dueAt,
                    onChange: event => setDueAt(event.target.value) })),
                draft.error && state.available ? h('p', { className: 'mimi-error', role: 'alert' }, draft.error) : null,
                h('div', { className: 'mimi-row' },
                  ...[10, 30].map(delay => h('button', { key: delay, type: 'button', disabled,
                    onClick: () => setDueAt(suggestedTime(delay)) }, `${delay} 分钟后`))),
                h('div', { className: 'mimi-row' },
                  h('button', { type: 'submit', className: 'mimi-primary', disabled: disabled || !draft.action }, editor ? '保存修改' : '添加提醒'),
                  editor ? h('button', { type: 'button', disabled: state.busy, onClick: resetEditor }, '取消修改') : null)),
              reminders.length ? h('ul', { 'aria-label': '待处理提醒' }, ...reminders.map(item => h('li', { key: item.id },
                h('div', { className: item.status === 'due' ? 'mimi-muted mimi-due' : 'mimi-muted' },
                  `${localDate(item.due_at)}${item.status === 'due' ? ' · 已到期' : ''}`),
                h('div', { className: 'mimi-item-text' }, item.text),
                h('div', { className: 'mimi-row mimi-item-actions' },
                  button('完成', { op: 'reminder.update', id: item.id, status: 'done' }, false, false, { 'aria-label': `完成：${item.text}` }),
                  button(item.status === 'due' ? '稍后 10 分钟' : '改为 10 分钟后',
                    { op: 'reminder.snooze', id: item.id, minutes: 10 }, false, false,
                    { 'aria-label': `10 分钟后提醒：${item.text}` }),
                  h('button', { type: 'button', disabled, onClick: () => edit(item), 'aria-label': `修改：${item.text}` }, '修改'),
                  button('取消', { op: 'reminder.update', id: item.id, status: 'cancelled' }, false, false, { 'aria-label': `取消：${item.text}` }),
                )))) : h('p', { className: 'mimi-empty' }, '还没有提醒，把想记住的事交给 Mimi。'),
            ) : h('div', { role: 'tabpanel', id: `${sectionId}-notices`, 'aria-labelledby': `${sectionId}-notices-tab` },
              notices.length ? h('ul', { 'aria-label': '最近通知' }, ...notices.map(item => h('li', { key: item.id },
                h('div', { className: 'mimi-muted' }, `${localDate(item.created_at)}${item.delivered ? '' : ' · 待提示'}`),
                h('div', { className: 'mimi-item-text' }, item.text)))) : h('p', { className: 'mimi-empty' }, '这里会保留专注和提醒的通知。'),
              notices.length ? button('清空最近通知', { op: 'notices.clear' }) : null,
            ),
          ),
          expansion ? h('section', { className: 'mimi-section', 'aria-label': 'Mimi 的小事' },
            h('h3', null, 'Mimi 的小事'),
            h('ul', { className: 'mimi-muted' },
              h('li', null, `便签 ${expansion.notes || 0} 条`),
              expansion.task
                ? h('li', null, `正在做：${expansion.task.current || expansion.task.title}（${expansion.task.progress}）`)
                : h('li', null, `待办任务 ${expansion.open_tasks || 0} 个`),
              expansion.next_step ? h('li', null, `明天先做：${expansion.next_step}`) : null,
              h('li', null, `小空间${expansion.scene_visible ? '开着' : '收着'}${expansion.music ? ' · 正在陪听' : ''}${expansion.toy ? ' · 在玩' : ''}`),
              h('li', null, `健康小卡：${(expansion.health || []).filter(p => p.enabled).length} 项开启`)),
            expansion.task?.current ? h('div', { className: 'mimi-row' },
              h('button', { type: 'button', disabled: disabled || !currentStep,
                onClick: () => { void run({ op: 'task.step.complete', id: expansion.task.id, step_id: currentStep.id }); } },
                `完成：${expansion.task.current}`),
              h('button', { type: 'button', disabled: disabled || !expansion.task.steps?.some(step => step.done),
                onClick: () => { void run({ op: 'task.undo', id: expansion.task.id }); } },
                '撤销上一步')) : null,
            h('form', { className: 'mimi-command', onSubmit: async event => {
              event.preventDefault();
              if (await run({ op: 'note.add', text: quickNote })) setQuickNote('');
            } },
            h('input', { type: 'text', value: quickNote, maxLength: 2000, disabled,
              'aria-label': '记一条便签', placeholder: '记一下…',
              onChange: event => setQuickNote(event.target.value) }),
            h('button', { type: 'submit', disabled: disabled || !quickNote.trim() }, '记下')),
            h('p', { className: 'mimi-muted' }, '更多操作在桌宠卡片里。'),
          ) : null,
          outfits?.items?.length ? h('section', { className: 'mimi-section', 'aria-label': 'Mimi 的造型' },
            h('h3', null, `造型（${outfits.items.filter(o => o.daily).length} 套可日常穿）`),
            h('ul', { className: 'mimi-muted' },
              ...outfits.items.map(item => h('li', { key: item.id },
                `${item.name_zh}${item.daily ? '' : '（展示）'} · ${item.actions.length} 个动作`))),
            h('p', { className: 'mimi-muted' }, '在桌宠右键菜单「造型」里切换。'),
          ) : null,
        );
      }

      ctx.effect(() => ctx.sidebarRightTabs.register({ id: ID, kind: KIND,
        title: () => 'Mimi · 专注与提醒',
        guide: [{ id: 'mimi-companion', order: 35, title: () => 'Mimi', description: () => '专注陪伴、勿扰与提醒' }],
      }), 'mimi-pet: companion tab');
      ctx.effect(() => ctx.slots.inject('sidebar.right.pane.tab', () => ctx.slots.register({
        name: 'sidebar.right.pane.tab', key: ID,
      }, CompanionBody)), 'mimi-pet: embedded companion body');
      ctx.effect(() => ctx.slots.inject('conversation.session.header.actions', () => ctx.slots.register({
        name: 'conversation.session.header.actions', id: 'mimi-companion', order: 35,
      }, HeaderAction)), 'mimi-pet: session header entry');
    }

    return { apply, inject: ['slots', 'sidebarRightTabs', 'sidebarRight', 'connection'], createPanelModel, localInput };
  },
});
