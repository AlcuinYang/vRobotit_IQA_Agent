// 设置页：填写大模型接口（API key、接口地址、模型名），查看数据存放位置
import { reactive, ref, computed, onMounted } from "vue";
import { fetchSettings, saveSettings, openLocalFile } from "../api.js";
import { state, refreshInfo, showToast } from "../store.js";

export default {
  name: "SettingsView",
  setup() {
    const current = ref(null);
    const loadError = ref("");
    const saving = ref(false);
    const saveError = ref("");
    const form = reactive({ api_key: "", base_url: "", model: "" });

    async function load() {
      try {
        current.value = await fetchSettings();
        form.base_url = current.value.base_url;
        form.model = current.value.model;
        form.api_key = "";
      } catch (err) {
        loadError.value = err.message || "读取设置失败";
      }
    }

    const statusText = computed(() => {
      const c = current.value;
      if (!c) return "";
      if (c.offline_forced) return "启动时指定了离线模式，保存的 key 下次不加 --offline 启动时生效";
      if (state.info.mode === "llm") return `已连接大模型：${state.info.model || c.model}`;
      return "离线演示模式：还没有填写 API key";
    });

    async function save(extra = {}) {
      saving.value = true;
      saveError.value = "";
      try {
        current.value = await saveSettings({ ...form, ...extra });
        form.api_key = "";
        await refreshInfo();
        showToast(state.info.mode === "llm" ? "已保存，正在使用大模型" : "已保存，当前为离线演示模式");
      } catch (err) {
        saveError.value = err.message || "保存失败";
      } finally {
        saving.value = false;
      }
    }

    function clearKey() {
      if (confirm("删除已保存的 API key？删除后切换为离线演示模式。")) save({ api_key: "", clear_key: true });
    }

    async function openDataDir() {
      try {
        await openLocalFile("data");
      } catch (err) {
        showToast(err.message || "打开失败");
      }
    }

    onMounted(load);

    return { current, loadError, saving, saveError, form, statusText, save, clearKey, openDataDir, state };
  },
  template: `
    <main class="view-pane scroll-view">
      <div class="page-wrap settings-wrap">
        <div class="page-head">
          <div>
            <h2>设置</h2>
            <p>连接大模型的接口。填写 API key 后才能用大模型对话和多模态基础评估，不填时为离线演示模式</p>
          </div>
        </div>

        <p v-if="loadError" class="record-hint error">{{ loadError }}</p>

        <template v-if="current">
          <section class="settings-card">
            <div class="settings-card-head">
              <h3>大模型接口</h3>
              <span class="settings-status" :class="{ on: state.info.mode === 'llm' }">
                <span class="status-dot" :class="{ offline: state.info.mode !== 'llm' }"></span>{{ statusText }}
              </span>
            </div>

            <label class="settings-field">
              <span>API key</span>
              <input
                v-model="form.api_key"
                type="password"
                autocomplete="off"
                :placeholder="current.key_set ? '已保存（' + current.key_hint + '），留空表示不修改' : '例如 sk-…'"
              />
              <button v-if="current.key_set" class="link-btn" type="button" @click="clearKey">删除已保存的 key</button>
            </label>

            <label class="settings-field">
              <span>接口地址</span>
              <input v-model="form.base_url" type="text" placeholder="https://…/v1" />
              <small>OpenAI 兼容的接口地址</small>
            </label>

            <label class="settings-field">
              <span>模型名</span>
              <input v-model="form.model" type="text" placeholder="deepseek-chat" />
            </label>

            <p class="settings-note">
              对话的大脑和多模态基础评估共用这套接口。填写 key 后，评估时图片会发送到上面的接口地址。
            </p>

            <div class="settings-actions">
              <span v-if="saveError" class="record-hint error">{{ saveError }}</span>
              <button class="settings-save" :disabled="saving" @click="save()">{{ saving ? "保存中…" : "保存" }}</button>
            </div>
          </section>

          <section class="settings-card">
            <div class="settings-card-head"><h3>数据位置</h3></div>
            <div class="settings-path"><span>设置文件</span><code>{{ current.config_file }}</code></div>
            <div class="settings-path"><span>评估记录、报告、上传的图片</span><code>{{ current.data_dir }}</code></div>
            <div v-if="current.desktop" class="settings-actions left">
              <button class="settings-secondary" @click="openDataDir">打开所在文件夹</button>
            </div>
          </section>
        </template>
      </div>
    </main>
  `,
};
