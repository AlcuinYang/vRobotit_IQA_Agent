// Main Chat View Component
import { ref, computed, nextTick, watch } from "vue";
import MessageItem from "./MessageItem.js";
import { imageUrl } from "../api.js";
import {
  state,
  currentSession,
  currentScenario,
  selectScenario,
  handleFileUpload,
  removePendingFile,
  openImageInspector,
  sendMessage,
} from "../store.js";

const QUICK_PROMPTS = [
  {
    label: "全项画质评估",
    prompt: "帮我全面评估这张图的画质",
    icon: '<path d="M12 3.5l2.2 5.3 5.8.5-4.4 3.8 1.3 5.6L12 15.8l-4.9 2.9 1.3-5.6L4 9.3l5.8-.5z"/>',
  },
  {
    label: "检查曝光",
    prompt: "这张图的曝光怎么样",
    icon: '<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2"/>',
  },
  {
    label: "画面发灰",
    prompt: "这图看着有点发灰",
    icon: '<circle cx="12" cy="12" r="8"/><path d="M12 4v16a8 8 0 0 0 0-16z" fill="currentColor"/>',
  },
  {
    label: "双图对比",
    prompt: "对比这两张图的画质表现",
    icon: '<rect x="3" y="5" width="8" height="14" rx="2"/><rect x="13" y="5" width="8" height="14" rx="2"/>',
  },
  {
    label: "白平衡与色彩",
    prompt: "看看这张图的白平衡和色彩",
    icon: '<path d="M12 3.5a8.5 8.5 0 1 0 0 17c1.2 0 1.8-.9 1.4-1.9-.5-1.2.3-2.3 1.6-2.3h1.7A3.8 3.8 0 0 0 20.5 12 8.5 8.5 0 0 0 12 3.5z"/>',
  },
];

export default {
  name: "ChatView",
  components: { MessageItem },
  setup() {
    const scrollBox = ref(null);
    const fileInput = ref(null);
    const textareaEl = ref(null);

    const isEmpty = computed(() => !currentSession.value || currentSession.value.items.length === 0);
    const placeholder = computed(() => {
      if (currentScenario.value?.unavailable) return "取消场景后可继续自由对话…";
      if (currentScenario.value) return currentScenario.value.hint;
      return state.guest ? "上传或拖入图片，再输入评估要求…" : "拖入图片（两张可对比）、粘贴截图或直接输入本地图片路径…";
    });
    const canSend = computed(() =>
      !state.busy && !currentScenario.value?.unavailable &&
      (Boolean(state.inputText.trim()) || state.pendingFiles.length > 0 || Boolean(state.pendingRegion))
    );

    function scrollToBottom() {
      nextTick(() => {
        if (scrollBox.value) {
          scrollBox.value.scrollTop = scrollBox.value.scrollHeight;
        }
      });
    }

    watch(
      () => currentSession.value?.id,
      () => scrollToBottom()
    );

    function autoResize() {
      const el = textareaEl.value;
      if (!el) return;
      el.style.height = "auto";
      el.style.height = Math.min(el.scrollHeight, 180) + "px";
    }

    function triggerUpload() {
      if (fileInput.value) fileInput.value.click();
    }

    async function onFilePicked(e) {
      await handleFileUpload(e.target.files);
      e.target.value = "";
      if (textareaEl.value) textareaEl.value.focus();
    }

    function onKeydown(e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        onSend();
      }
    }

    function onSend() {
      if (!canSend.value) return;
      sendMessage(null, scrollToBottom);
      nextTick(() => {
        if (textareaEl.value) textareaEl.value.style.height = "auto";
      });
    }

    function pickQuickPrompt(prompt) {
      state.inputText = prompt;
      nextTick(() => {
        autoResize();
        if (textareaEl.value) textareaEl.value.focus();
      });
    }

    function openCropForFirstPending() {
      if (!state.pendingFiles.length) return;
      openImageInspector(state.pendingFiles[0].path, { mode: "crop" });
    }

    return {
      state,
      currentSession,
      currentScenario,
      selectScenario,
      QUICK_PROMPTS,
      scrollBox,
      fileInput,
      textareaEl,
      isEmpty,
      canSend,
      placeholder,
      imageUrl,
      autoResize,
      triggerUpload,
      onFilePicked,
      onKeydown,
      onSend,
      pickQuickPrompt,
      removePendingFile,
      openImageInspector,
      openCropForFirstPending,
      scrollToBottom,
    };
  },
  template: `
    <main class="view-pane chat-view" :class="{ 'is-empty': isEmpty }">
      <div ref="scrollBox" class="messages-scroll">
        <div v-if="isEmpty" class="hero">
          <img class="hero-emblem" src="/static/img/logo.png" alt="IQAgent">
          <h1>想看看哪张图的画质？</h1>
          <p class="hero-sub">{{ currentScenario?.id === 'competitive' ? '同场景分组 · 分项评分 · 局部对照与重排' : currentScenario?.id === 'screening' ? '逐张检查技术缺陷 · 三档复核 · 保留原图' : currentScenario?.label || '支持单图评估、框选局部评估、上传两张图自动对比，以及批量目录评估' }}</p>
        </div>

        <template v-else-if="currentSession">
          <MessageItem
            v-for="(item, idx) in currentSession.items"
            :key="currentSession.id + idx"
            :item="item"
            :is-latest="idx === currentSession.items.length - 1"
            @request-upload="triggerUpload"
            @scroll-bottom="scrollToBottom"
          />
        </template>
      </div>

      <div class="composer-wrap">
        <div class="composer">
          <div v-if="currentScenario || state.pendingFiles.length || state.pendingRegion" class="attachments-row">
            <div v-if="currentScenario" class="pending-region-chip">
              <span>{{ currentScenario.label }}</span>
              <button title="取消评测场景" aria-label="取消评测场景" @click="selectScenario(null)">×</button>
            </div>
            <div v-for="(p, idx) in state.pendingFiles" :key="p.path" class="att-card">
              <img
                :src="imageUrl(p.path)"
                :alt="p.name"
                title="点击查看直方图或框选局部区域"
                @click="openImageInspector(p.path, { mode: 'crop' })"
              />
              <span v-if="state.pendingFiles.length === 2" class="att-badge">{{ idx === 0 ? '图 A' : '图 B' }}</span>
              <button class="att-remove" title="移除" @click="removePendingFile(idx)">×</button>
            </div>

            <div v-if="state.pendingRegion" class="pending-region-chip">
              <span>局部选区：{{ state.pendingRegion.width }}×{{ state.pendingRegion.height }} ({{ state.pendingRegion.x }}, {{ state.pendingRegion.y }})</span>
              <button title="清除局部选区" @click="state.pendingRegion = null">×</button>
            </div>
          </div>

          <div v-if="currentScenario?.unavailable" role="status" class="scenario-notice">{{ currentScenario.unavailable }}</div>
          <textarea
            ref="textareaEl"
            v-model="state.inputText"
            class="composer-input"
            rows="1"
            :placeholder="placeholder"
            @input="autoResize"
            @keydown="onKeydown"
          ></textarea>

          <div class="composer-bar">
            <div class="cb-left">
              <button class="tool-btn" title="上传本地图片（可多选）" @click="triggerUpload">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <rect x="3.5" y="4.5" width="17" height="15" rx="3"/><circle cx="9" cy="10" r="1.5"/><path d="M20.5 15.5l-4.5-4.5-8.5 8.5"/>
                </svg>
                <span>图片</span>
              </button>

              <template v-if="['competitive', 'screening'].includes(currentScenario?.id)">
                <button class="tool-btn" @click="$refs.folder.click()">文件夹</button>
                <input type="file" ref="folder" webkitdirectory multiple hidden @change="onFilePicked">
              </template>
              <button
                v-if="state.pendingFiles.length === 1"
                class="tool-btn"
                title="在图上框选指定区域做局部评估"
                @click="openCropForFirstPending"
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
                  <path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M18 22V8a2 2 0 0 0-2-2H2"/>
                </svg>
                <span>框选局部</span>
              </button>

              <span v-if="state.pendingFiles.length === 2 && !currentScenario?.unavailable" class="pair-hint">{{ currentScenario?.id === 'screening' ? '已附 2 张图，默认逐张筛查' : '已附 2 张图，发送后默认进行双图对比' }}</span>
              <input ref="fileInput" type="file" accept="image/*" multiple hidden @change="onFilePicked" />
            </div>

            <button class="send-btn" title="发送 (Enter)" :disabled="!canSend" @click="onSend">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 19V5M6 11l6-6 6 6"/>
              </svg>
            </button>
          </div>
        </div>

        <div v-if="isEmpty && !currentScenario?.unavailable" class="quick-prompts">
          <button
            v-for="(q, idx) in QUICK_PROMPTS"
            :key="idx"
            class="q-chip"
            @click="pickQuickPrompt(q.prompt)"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" v-html="q.icon"></svg>
            <span>{{ q.label }}</span>
          </button>
        </div>
      </div>
    </main>
  `,
};
