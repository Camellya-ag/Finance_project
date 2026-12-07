<script setup>
// 仿 DeepSeek 会话侧栏（OQ-42）：新建对话；会话按今天/昨天/7 天内/30 天内/更早分组；
// 悬停出现"更多"，下拉有重命名、删除。后端接口未就绪（404）时显示错误态，不写假数据（OQ-36）。
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { MessageSquarePlus, MoreHorizontal, Pencil, Trash2, RefreshCw } from 'lucide-vue-next'
import api from '../../api/index.js'
import { groupSessions } from '../../utils/sessionGrouping.js'

const props = defineProps({
  agentType: { type: String, required: true },
  currentSessionId: { type: String, default: '' },
})
const emit = defineEmits(['select', 'new'])

const sessions = ref([])
const loading = ref(false)
// unavailable: '' 正常 | 'unavailable' 后端未就绪（404） | 'error' 其他错误
const unavailable = ref('')
const errorMessage = ref('')
const creating = ref(false)

// 本地新建的会话还没发过第一条消息时后端没有记录，置顶显示一个占位项
const pendingDraft = computed(() =>
  props.currentSessionId && !sessions.value.some((s) => s.session_id === props.currentSessionId),
)

const groups = computed(() => groupSessions(sessions.value))

async function load() {
  loading.value = true
  const res = await api.chatSessions({ agent_type: props.agentType, page: 1, page_size: 100 })
  loading.value = false
  if (res.code === 200) {
    sessions.value = res.data?.items || []
    unavailable.value = ''
    errorMessage.value = ''
    return
  }
  sessions.value = []
  if (res.code === 404) {
    unavailable.value = 'unavailable'
    errorMessage.value = ''
  } else {
    unavailable.value = 'error'
    errorMessage.value = `【${res.code}】${res.message || '加载失败'}`
  }
}
onMounted(load)

function onNew() {
  creating.value = true
  emit('new')
  setTimeout(() => { creating.value = false }, 300)
}

function onSelect(session) {
  if (session.session_id === props.currentSessionId) return
  emit('select', session)
}

async function onRename(session) {
  try {
    const { value } = await ElMessageBox.prompt('输入新的会话名称', '重命名会话', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputValue: session.title || '',
      inputValidator: (v) => {
        const t = (v || '').trim()
        if (!t) return '名称不能为空'
        if (t.length > 50) return '名称最长 50 字'
        return true
      },
    })
    const title = (value || '').trim()
    if (!title || title === session.title) return
    const res = await api.chatSessionRename(session.session_id, title)
    if (res.code === 200) {
      session.title = title
      ElMessage.success('已重命名')
    } else {
      ElMessage.error(`【${res.code}】${res.message || '重命名失败'}`)
    }
  } catch { /* 用户取消 */ }
}

async function onDelete(session) {
  try {
    await ElMessageBox.confirm(`删除会话「${session.title || '未命名会话'}」？删除后不可恢复。`, '删除会话', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch { return }
  const res = await api.chatSessionDelete(session.session_id)
  if (res.code === 200) {
    sessions.value = sessions.value.filter((s) => s.session_id !== session.session_id)
    ElMessage.success('已删除')
    // 删除的是当前会话：回到新对话
    if (session.session_id === props.currentSessionId) emit('new')
  } else {
    ElMessage.error(`【${res.code}】${res.message || '删除失败'}`)
  }
}

function onDropdownCommand(command, session) {
  if (command === 'rename') onRename(session)
  else if (command === 'delete') onDelete(session)
}

// 发完第一条消息后由父组件调用，取回后端生成的标题
defineExpose({ reload: load })
</script>

<template>
  <aside class="session-sidebar">
    <div class="session-sidebar-top">
      <el-button class="session-new-btn" type="primary" :loading="creating" @click="onNew">
        <MessageSquarePlus :size="15" style="margin-right:5px" />新建对话
      </el-button>
    </div>

    <div class="session-list">
      <div v-if="loading" class="session-state tiny muted">加载中…</div>

      <template v-else-if="unavailable">
        <div class="session-state">
          <div class="tiny muted" style="line-height:1.8">
            {{ unavailable === 'unavailable' ? '会话记录暂不可用（后端接口就绪后自动恢复）' : errorMessage }}
          </div>
          <el-button v-if="unavailable === 'error'" size="small" text type="primary" class="mt-8" @click="load">
            <RefreshCw :size="12" style="margin-right:3px" />重试
          </el-button>
        </div>
      </template>

      <template v-else>
        <!-- 本地新建、尚未归档的会话占位 -->
        <div v-if="pendingDraft" class="session-group">
          <div class="session-group-label tiny muted">当前</div>
          <div class="session-item is-active">
            <span class="session-title">新对话</span>
          </div>
        </div>

        <div v-for="group in groups" :key="group.label" class="session-group">
          <div class="session-group-label tiny muted">{{ group.label }}</div>
          <div
            v-for="session in group.items"
            :key="session.session_id"
            class="session-item"
            :class="{ 'is-active': session.session_id === currentSessionId }"
            @click="onSelect(session)"
          >
            <span class="session-title" :title="session.title || '未命名会话'">{{ session.title || '未命名会话' }}</span>
            <el-dropdown
              trigger="click"
              class="session-more"
              @command="(cmd) => onDropdownCommand(cmd, session)"
              @click.stop
            >
              <button type="button" class="session-more-btn" aria-label="更多操作" @click.stop>
                <MoreHorizontal :size="14" />
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="rename"><Pencil :size="13" style="margin-right:6px;vertical-align:-2px" />重命名</el-dropdown-item>
                  <el-dropdown-item command="delete"><span style="color:var(--el-color-danger)"><Trash2 :size="13" style="margin-right:6px;vertical-align:-2px" />删除</span></el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>

        <div v-if="!groups.length && !pendingDraft" class="session-state tiny muted">暂无会话记录</div>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.session-sidebar {
  width: 260px;
  flex: 0 0 260px;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--glass-border);
  background: var(--glass-content-bg);
  min-height: 0;
}
.session-sidebar-top { padding: 12px 12px 8px; }
.session-new-btn { width: 100%; border-radius: 10px; }
.session-list { flex: 1; overflow-y: auto; padding: 4px 8px 16px; min-height: 0; }
.session-state { padding: 14px 8px; }
.session-group { margin-top: 10px; }
.session-group-label { padding: 4px 8px 5px; letter-spacing: 0.4px; }
.session-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 8px 8px;
  border-radius: 9px;
  cursor: pointer;
  font-size: 12.5px;
  color: var(--text-secondary);
  transition: background-color 140ms ease-out;
}
.session-item:hover { background: rgba(255, 255, 255, 0.72); }
.session-item.is-active {
  background: rgba(255, 255, 255, 0.92);
  color: var(--navy-900);
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.07);
}
html.reduce-transparency .session-item:hover { background: #f1f5f9; }
html.reduce-transparency .session-item.is-active { background: #fff; }
.session-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.session-more { flex: 0 0 auto; }
.session-more-btn {
  display: none;
  border: none;
  background: transparent;
  padding: 2px;
  border-radius: 5px;
  color: var(--muted);
  align-items: center;
}
.session-item:hover .session-more-btn, .session-item.is-active .session-more-btn { display: inline-flex; }
.session-more-btn:hover { background: rgba(15, 23, 42, 0.08); color: var(--text); }
</style>
