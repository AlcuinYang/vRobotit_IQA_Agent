// Sidebar Navigation Component
import { computed, ref } from "vue";
import {
  state,
  currentSession,
  currentScenario,
  selectScenario,
  mountedModelCount,
  switchView,
  createNewSession,
  selectSession,
  removeSession,
  toggleTheme,
  setSidebarCollapsed,
} from "../store.js";

export default {
  name: "SidebarNav",
  setup() {
    const modeLabel = computed(() => {
      if (state.info.mode === "connecting") return "连接中…";
      if (state.info.mode === "disconnected") return "未连接";
      if (state.info.mode === "offline") return "离线演示";
      return state.info.model || "在线模型";
    });

    const isOfflineDot = computed(() => state.info.mode !== "llm");

    return {
      state,
      currentSession,
      currentScenario,
      selectScenario,
      scenariosOpen: ref(false),
      mountedModelCount,
      modeLabel,
      isOfflineDot,
      switchView,
      createNewSession,
      selectSession,
      removeSession,
      toggleTheme,
      setSidebarCollapsed,
    };
  },
  template: `
    <aside class="sidebar">
      <div class="sb-top">
        <button class="brand-lockup" title="回到对话" @click="switchView('chat')">
          <img class="brand-mark" src="/static/img/logo.png" alt="">
          <span class="brand-name">IQAgent</span>
        </button>
        <button class="ghost-btn" title="收起侧边栏" @click="setSidebarCollapsed(true)">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16"/>
          </svg>
        </button>
      </div>

      <button class="new-chat-btn" @click="createNewSession">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>
        <span>新会话</span>
      </button>

      <nav class="sb-nav">
        <template v-if="state.info.scenarios?.length">
          <button class="nav-item" :aria-expanded="scenariosOpen" @click="scenariosOpen = !scenariosOpen">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
              <path d="m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5"/>
            </svg>
            <span>评测场景</span>
            <svg class="scenario-arrow" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
              <path :d="scenariosOpen ? 'M4 6l4 4 4-4' : 'M6 4l4 4-4 4'"/>
            </svg>
          </button>
          <template v-if="scenariosOpen">
            <button v-for="s in state.info.scenarios" :key="s.id" class="nav-item scenario-choice"
              :class="{ active: currentScenario?.id === s.id }" :aria-pressed="currentScenario?.id === s.id"
              :title="s.unavailable || s.hint" @click="selectScenario(s.id)">
              <span>{{ s.label }}</span>
              <span v-if="s.unavailable" class="nav-badge muted">未接入</span>
            </button>
          </template>
        </template>
        <button class="nav-item" :class="{ active: state.activeView === 'caps' }" @click="switchView('caps')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <rect x="4" y="4" width="7" height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/><rect x="4" y="13" width="7" height="7" rx="2"/><path d="M16.5 13.5v6M13.5 16.5h6"/>
          </svg>
          <span>特色模型</span>
          <span class="nav-badge">{{ mountedModelCount }}</span>
        </button>

        <button class="nav-item" :class="{ active: state.activeView === 'traces' }" @click="switchView('traces')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 12h4l3-8 4 16 3-8h4"/>
          </svg>
          <span>评估记录</span>
          <span class="nav-badge muted">{{ state.runs.length }}</span>
        </button>
      </nav>

      <div class="sb-section">最近会话</div>
      <div class="session-list">
        <div
          v-for="s in state.sessions"
          :key="s.id"
          class="session"
          :class="{ active: state.activeView === 'chat' && currentSession && s.id === currentSession.id }"
          @click="selectSession(s.id)"
        >
          <span class="session-title">{{ s.title }}</span>
          <button class="session-del" title="删除会话" @click.stop="removeSession(s.id)">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
      </div>

      <div class="sb-foot">
        <span v-if="state.guest" class="status-pill">访客 · {{ modeLabel }}</span>
        <button v-else class="status-pill" :title="state.info.mode === 'offline' ? '离线演示模式，点击去设置里填写 API key' : ('在线模型：' + (state.info.model || '') + '，点击修改设置')" @click="switchView('settings')">
          <span class="status-dot" :class="{ offline: isOfflineDot }"></span>
          <span class="status-text">{{ modeLabel }}</span>
        </button>
        <div class="sb-foot-actions">
        <button v-if="!state.guest" class="ghost-btn" :class="{ active: state.activeView === 'settings' }" title="设置" @click="switchView('settings')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="3"/>
            <path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3h0a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8v0a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>
          </svg>
        </button>
        <button class="ghost-btn" title="切换明暗主题" @click="toggleTheme">
          <svg v-if="state.theme === 'dark'" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>
          </svg>
          <svg v-else width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>
          </svg>
        </button>
        </div>
      </div>
    </aside>
  `,
};
