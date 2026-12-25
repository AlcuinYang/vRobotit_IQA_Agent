import ScenarioReview from "./ScenarioReview.js";
// Single Chat Message Item Component
import { ref, computed } from "vue";
import AssessmentCard from "./AssessmentCard.js";
import { imageUrl, downloadUrl, exportAssessmentReport } from "../api.js";
import { renderMarkdown, cleanAssistantProse } from "../markdown.js";
import { FOLLOWUP_ICONS } from "../icons.js";
import {
  state,
  currentSession,
  showToast,
  switchView,
  openTraceDrawer,
  openImageInspector,
  sendMessage,
  openReportFile,
} from "../store.js";

const FORMATS = [
  ["pdf", "PDF"],
  ["docx", "Word"],
  ["html", "HTML"],
  ["md", "MD"],
];

export default {
  name: "MessageItem",
  components: { AssessmentCard, ScenarioReview },
  props: {
    item: { type: Object, required: true },
    isLatest: { type: Boolean, default: false },
  },
  emits: ["request-upload", "scroll-bottom"],
  setup(props, { emit }) {
    const exporting = ref(false);
    const exportStatus = ref(null); // { ok: boolean, text: string, href?: string }

    const hasCard = computed(() =>
      Boolean(
        props.item.assessment &&
        (Array.isArray(props.item.assessment.results) || Array.isArray(props.item.assessment.regions))
      )
    );

    const cleanedProse = computed(() => cleanAssistantProse(props.item.text, hasCard.value));
    const renderedHtml = computed(() => renderMarkdown(cleanedProse.value));

    const editing = ref(false);
    const editText = ref("");
    const original = computed(() => {
      if (props.item.role === "user") return props.item;
      const items = currentSession.value?.items || [];
      const index = items.indexOf(props.item);
      return index < 1 ? null : items.slice(0, index).reverse().find(i => i.role === "user");
    });
    function resend(text) {
      if (!original.value || state.busy || !text.trim()) return;
      editing.value = false;
      sendMessage(text, () => emit("scroll-bottom"), original.value);
    }
    function editMessage() {
      editText.value = props.item.text;
      editing.value = true;
    }

    async function copyReport() {
      try {
        const text = (props.item.role === "user" ? props.item.text : cleanedProse.value || props.item.text) || "";
        if (navigator.clipboard) {
          await navigator.clipboard.writeText(text);
        } else {
          // 校园网 HTTP 页面没有异步剪贴板 API。
          const field = document.createElement("textarea");
          field.value = text;
          field.style.position = "fixed";
          field.style.opacity = "0";
          document.body.appendChild(field);
          try {
            field.select();
            if (!document.execCommand("copy")) throw new Error("copy");
          } finally {
            field.remove();
          }
        }
        showToast("已复制");
      } catch {
        showToast("复制失败");
      }
    }

    async function handleExport(fmt) {
      if (!props.item.assessmentId || exporting.value) return;
      exporting.value = true;
      exportStatus.value = { ok: true, text: "生成中…" };
      try {
        const data = await exportAssessmentReport(
          props.item.assessmentId,
          fmt,
          cleanedProse.value || props.item.text || ""
        );
        if (data.path) {
          const href = downloadUrl(data.path);
          const name = data.path.split(/[\\/]/).pop();
          exportStatus.value = { ok: true, text: name, href };
          if (state.info.desktop) {
            openReportFile(data.path); // 客户端窗口里不能下载，直接用默认程序打开
          } else {
            window.open(href, "_blank");
          }
        } else {
          const err = String(data.error || "导出失败");
          exportStatus.value = {
            ok: false,
            text: err.includes("No module named") ? "缺少导出依赖（请运行 pip install -e .）" : err,
          };
        }
      } catch {
        exportStatus.value = { ok: false, text: "网络错误" };
      } finally {
        exporting.value = false;
      }
    }

    function handleFollowup(s) {
      if (s.action === "upload") {
        emit("request-upload");
      } else if (s.action === "models") {
        switchView("caps");
      } else if (s.value) {
        sendMessage(s.value, () => emit("scroll-bottom"));
      }
    }

    function followupIcon(action) {
      return FOLLOWUP_ICONS[action] || FOLLOWUP_ICONS.send;
    }

    function formatToolStatus(t) {
      if (t.status === "running") return "执行中…";
      return t.ok !== false ? "完成" : "出错";
    }

    function formatJson(val) {
      try {
        return JSON.stringify(val, null, 2);
      } catch {
        return String(val ?? "");
      }
    }

    return {
      state,
      FORMATS,
      exporting,
      exportStatus,
      hasCard,
      cleanedProse,
      renderedHtml,
      imageUrl,
      copyReport, editing, editText, original, resend, editMessage,
      handleExport,
      handleFollowup,
      followupIcon,
      formatToolStatus,
      formatJson,
      openTraceDrawer,
      openImageInspector,
    };
  },
  template: `
    <!-- User Message -->
    <div v-if="item.role === 'user'" class="msg user">
      <div v-if="item.images && item.images.length" class="user-thumbs">
        <div v-for="p in item.images" :key="p" class="user-thumb-item">
          <img
            :src="imageUrl(p)"
            alt=""
            title="点击打开画质检视器"
            @click="openImageInspector(p, { secondImagePath: item.images.length === 2 ? item.images.find(x => x !== p) : null, region: item.region })"
            @error="$event.target.style.display = 'none'"
          />
        </div>
      </div>
      <div v-if="item.region" class="region-pill">
        局部区域：x={{ item.region.x }}, y={{ item.region.y }}, {{ item.region.width }}×{{ item.region.height }}
      </div>
      <form v-if="editing" class="message-edit" @submit.prevent="resend(editText)">
        <textarea aria-label="修改指令" v-model="editText" rows="3"></textarea>
        <div><button type="button" class="message-icon" @click="editing = false" title="取消" aria-label="取消">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>
        </button>
        <button class="message-icon" :disabled="state.busy || !editText.trim()" title="修改并重发" aria-label="修改并重发">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 12 16-8-5 16-4-6-7-2zM11 14l9-10"/></svg>
        </button></div>
      </form>
      <div v-else class="user-bubble">{{ item.text }}</div>
      <div v-if="!editing" class="message-tools">
        <button class="message-icon" @click="copyReport" title="复制" aria-label="复制">
          <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="13" rx="3"/><path d="M15 8V6a3 3 0 0 0-3-3H6a3 3 0 0 0-3 3v8a3 3 0 0 0 3 3h2"/></svg>
        </button>
        <button class="message-icon" :disabled="state.busy" @click="editMessage" title="修改" aria-label="修改">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 5 4 4M4 20l4.5-1 12-12a2.8 2.8 0 0 0-4-4l-12 12L4 20z"/></svg>
        </button>
      </div>
    </div>

    <!-- Legacy standalone tool item compatibility -->
    <div v-else-if="item.role === 'tool'" class="msg assistant">
      <details class="trace" :class="{ error: item.ok === false }">
        <summary>
          <span class="trace-dot"></span>
          <span>{{ item.name }} · {{ item.ok === false ? '出错' : '完成' }}</span>
        </summary>
        <pre>{{ formatJson(item.detail) }}</pre>
      </details>
    </div>

    <!-- Assistant Message (Streaming & Completed) -->
    <div v-else class="msg assistant">
      <!-- Real-time tool calls -->
      <div v-if="item.tools && item.tools.length" class="trace-group">
        <details
          v-for="(t, idx) in item.tools"
          :key="idx"
          class="trace"
          :class="{ running: t.status === 'running', error: t.ok === false }"
        >
          <summary>
            <span class="trace-dot"></span>
            <span>{{ t.name }} · {{ formatToolStatus(t) }}</span>
            <svg class="trace-chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <path d="M9 6l6 6-6 6"/>
            </svg>
          </summary>
          <pre>{{ formatJson(t.detail) }}</pre>
        </details>
      </div>

      <!-- Structured IQA Card -->
      <AssessmentCard v-if="hasCard" :assessment="item.assessment" />

      <ScenarioReview v-if="item.review" :review="item.review" />

      <!-- Waiting indicator before first token arrives -->
      <div v-if="item.streaming && !cleanedProse" class="thinking">
        <span class="thinking-dots"><b></b><b></b><b></b></span>
        <span>{{ item.tools && item.tools.some(t => t.status === 'running') ? '正在运行评估能力…' : '正在整理画质报告…' }}</span>
      </div>

      <!-- Streaming / Final Markdown Prose -->
      <div
        v-if="cleanedProse"
        class="prose"
        :class="{ streaming: item.streaming }"
        v-html="renderedHtml"
      ></div>

      <!-- Export, Copy & F16 Trace Inspector Actions -->
      <div v-if="item.assessmentId && !item.streaming" class="msg-actions">
        <div class="act-group">
          <span class="act-label">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>
            </svg>
            导出
          </span>
          <button
            v-for="[fmt, label] in FORMATS"
            :key="fmt"
            class="act-btn"
            :disabled="exporting"
            @click="handleExport(fmt)"
          >
            {{ label }}
          </button>
        </div>


        <button class="act-icon-btn trace-btn" title="查看这次评估的完整记录" @click="openTraceDrawer(item.assessmentId)">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 12h4l3-8 4 16 3-8h4"/>
          </svg>
          <span>评估记录</span>
        </button>

        <span v-if="exportStatus" class="export-feedback" :class="{ err: !exportStatus.ok }">
          <a v-if="exportStatus.href" :href="exportStatus.href" target="_blank">{{ exportStatus.text }}</a>
          <template v-else>{{ exportStatus.text }}</template>
        </span>
      </div>

      <div v-if="!item.streaming" class="message-tools">
        <button v-if="item.text || item.assessmentId" class="message-icon" @click="copyReport" title="复制" aria-label="复制">
          <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="13" rx="3"/><path d="M15 8V6a3 3 0 0 0-3-3H6a3 3 0 0 0-3 3v8a3 3 0 0 0 3 3h2"/></svg>
        </button>
        <button v-if="original" class="message-icon" :disabled="state.busy" @click="resend(original.text)" title="重新生成" aria-label="重新生成">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 10a8 8 0 1 0-1 7M20 4v6h-6"/></svg>
        </button>
      </div>
      <!-- Contextual Follow-up Chips -->
      <div
        v-if="isLatest && !state.busy && !item.streaming && item.suggestions && item.suggestions.length"
        class="followups"
      >
        <button
          v-for="(s, idx) in item.suggestions"
          :key="idx"
          class="f-chip"
          @click="handleFollowup(s)"
        >
          <svg
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.9"
            stroke-linecap="round"
            stroke-linejoin="round"
            v-html="followupIcon(s.action)"
          ></svg>
          <span>{{ s.label }}</span>
        </button>
      </div>
    </div>
  `,
};
