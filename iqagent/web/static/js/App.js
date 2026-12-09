// Root Vue 3 Application Component
import { ref, onMounted, onBeforeUnmount } from "vue";
import SidebarNav from "./components/SidebarNav.js";
import TopBar from "./components/TopBar.js";
import ChatView from "./components/ChatView.js";
import ModelsView from "./components/ModelsView.js";
import TracesView from "./components/TracesView.js";
import SettingsView from "./components/SettingsView.js";
import TraceDrawer from "./components/TraceDrawer.js";
import ImageInspectorModal from "./components/ImageInspectorModal.js";
import {
  state,
  bootstrapApp,
  handleFileUpload,
  closeImageInspector,
  closeTraceDrawer,
  openReportFile,
} from "./store.js";

export default {
  name: "App",
  components: {
    SidebarNav,
    TopBar,
    ChatView,
    ModelsView,
    TracesView,
    SettingsView,
    TraceDrawer,
    ImageInspectorModal,
  },
  setup() {
    const dragging = ref(false);
    let dragDepth = 0;

    function onDragEnter(e) {
      e.preventDefault();
      dragDepth++;
      dragging.value = true;
    }

    function onDragOver(e) {
      e.preventDefault();
    }

    function onDragLeave() {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) dragging.value = false;
    }

    function onDrop(e) {
      e.preventDefault();
      dragDepth = 0;
      dragging.value = false;
      if (e.dataTransfer?.files?.length) {
        handleFileUpload(e.dataTransfer.files);
      }
    }

    function onPaste(e) {
      const files = [...(e.clipboardData?.items || [])]
        .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
        .map((it) => it.getAsFile())
        .filter(Boolean);
      if (files.length) {
        e.preventDefault();
        handleFileUpload(files);
      }
    }

    // 客户端窗口里点报告链接不会下载，改成用系统默认程序打开（报告链接出现在导出提示和回复正文里）
    function onReportLinkClick(e) {
      if (!state.info.desktop) return;
      const link = e.target.closest && e.target.closest('a[href^="/api/download?path="]');
      if (!link) return;
      e.preventDefault();
      const path = new URL(link.href, location.origin).searchParams.get("path");
      if (path) openReportFile(path);
    }

    function onKeydown(e) {
      if (e.key === "Escape") {
        if (state.inspector.open) closeImageInspector();
        else if (state.drawer.open) closeTraceDrawer();
      }
    }

    onMounted(() => {
      bootstrapApp();
      window.addEventListener("dragenter", onDragEnter);
      window.addEventListener("dragover", onDragOver);
      window.addEventListener("dragleave", onDragLeave);
      window.addEventListener("drop", onDrop);
      document.addEventListener("paste", onPaste);
      document.addEventListener("keydown", onKeydown);
      document.addEventListener("click", onReportLinkClick);
    });

    onBeforeUnmount(() => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("drop", onDrop);
      document.removeEventListener("paste", onPaste);
      document.removeEventListener("keydown", onKeydown);
      document.removeEventListener("click", onReportLinkClick);
    });

    return {
      state,
      dragging,
    };
  },
  template: `
    <div class="app-shell" :class="{ 'sidebar-collapsed': state.sidebarCollapsed }">
      <SidebarNav />

      <div class="workspace">
        <TopBar />
        <ChatView v-show="state.activeView === 'chat'" />
        <ModelsView v-if="state.activeView === 'caps'" />
        <TracesView v-if="state.activeView === 'traces'" />
        <SettingsView v-if="state.activeView === 'settings'" />
      </div>

      <div v-if="dragging" class="drop-mask">
        <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 16V4m0 0l-4 4m4-4l4 4"/><path d="M4 17v1a3 3 0 0 0 3 3h10a3 3 0 0 0 3-3v-1"/>
        </svg>
        <span>松开即可添加图片（拖入 2 张可自动对比）</span>
      </div>

      <TraceDrawer />
      <ImageInspectorModal />

      <div class="toast-pill" :class="{ show: state.toastVisible }">{{ state.toastMsg }}</div>
    </div>
  `,
};
