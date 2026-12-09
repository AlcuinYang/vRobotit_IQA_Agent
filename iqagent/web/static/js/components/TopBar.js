// TopBar Component
import { computed } from "vue";
import {
  state,
  currentSession,
  mountedModelCount,
  switchView,
  setSidebarCollapsed,
} from "../store.js";

export default {
  name: "TopBar",
  setup() {
    const titleText = computed(() => {
      if (state.activeView === "caps") return "特色模型";
      if (state.activeView === "traces") return "评估记录";
      if (state.activeView === "settings") return "设置";
      if (currentSession.value && currentSession.value.items.length > 0) {
        return currentSession.value.title;
      }
      return "";
    });

    return {
      state,
      mountedModelCount,
      titleText,
      switchView,
      setSidebarCollapsed,
    };
  },
  template: `
    <header class="topbar">
      <div class="tb-left">
        <button
          v-if="state.sidebarCollapsed"
          class="ghost-btn"
          title="展开侧边栏"
          @click="setSidebarCollapsed(false)"
        >
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16"/>
          </svg>
        </button>
        <span class="tb-title">{{ titleText }}</span>
      </div>

      <div class="tb-right">
        <button
          class="top-chip"
          :class="{ active: state.activeView === 'traces' }"
          title="以往每次评估的结果和报告"
          @click="switchView(state.activeView === 'traces' ? 'chat' : 'traces')"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 12h4l3-8 4 16 3-8h4"/>
          </svg>
          <span>评估记录</span>
        </button>

        <button
          class="top-chip"
          :class="{ active: state.activeView === 'caps' }"
          title="管理特色模型挂载状态"
          @click="switchView(state.activeView === 'caps' ? 'chat' : 'caps')"
        >
          <i></i>
          <span>{{ mountedModelCount }} 特色模型</span>
        </button>
      </div>
    </header>
  `,
};
