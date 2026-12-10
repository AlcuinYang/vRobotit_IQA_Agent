// Single Chat Message Item Component
import { ref, computed } from "vue";
import AssessmentCard from "./AssessmentCard.js";
import { imageUrl, downloadUrl, exportAssessmentReport } from "../api.js";
import { renderMarkdown, cleanAssistantProse } from "../markdown.js";
import { FOLLOWUP_ICONS } from "../icons.js";
import {
  state,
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
  components: { AssessmentCard },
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

    async function copyReport() {
      try {
        await navigator.clipboard.writeText(cleanedProse.value || props.item.text || "");
        showToast("已复制报告内容");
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
      copyReport,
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
      <div class="user-bubble">{{ item.text }}</div>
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

        <button class="act-icon-btn" @click="copyReport">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
            <rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
          </svg>
          <span>复制</span>
        </button>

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
