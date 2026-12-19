<script setup lang="ts">
import { ref } from 'vue'
import { LogOut, X } from 'lucide-vue-next'
import { account, auth, type User } from './account'

const props = defineProps<{ user: User }>()
const modal = ref<HTMLDialogElement>()
const picker = ref<HTMLInputElement>()
const editingPassword = ref(false)
const username = ref('')
const gender = ref<User['extra']['gender']>('unknown')
const current = ref('')
const password = ref('')
const confirm = ref('')
const busy = ref(false)
const error = ref('')
const message = ref('')

function reset(changePassword = false) {
  editingPassword.value = changePassword
  username.value = props.user.username
  gender.value = props.user.extra.gender
  current.value = password.value = confirm.value = error.value = message.value = ''
}

function openProfile() {
  reset()
  modal.value?.showModal()
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = message.value = ''
  try {
    await action()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function save() {
  perform(async () => {
    if (editingPassword.value) {
      await auth('change-password', {
        currentPassword: current.value,
        newPassword: password.value,
        newPasswordConfirm: confirm.value,
      })
      reset(true)
      message.value = '密码已更新'
    } else {
      account.value = await auth('profile', { username: username.value, gender: gender.value }, 'PATCH')
      message.value = '资料已保存'
    }
  })
}

function avatar(file?: File) {
  perform(async () => {
    const body = new FormData()
    if (file) {
      if (file.size > 5 * 1024 * 1024) throw new Error('头像不能超过 5 MB')
      body.append('file', file)
    }
    account.value = (await auth('avatar', file ? body : undefined, file ? 'POST' : 'DELETE')).user
  })
}

function pick() {
  const file = picker.value?.files?.[0]
  if (file) avatar(file)
  if (picker.value) picker.value.value = ''
}

function logout() {
  perform(async () => {
    await auth('logout', {})
    account.value = null
  })
}
</script>

<template>
  <button
    class="avatar"
    aria-label="个人资料"
    :title="user.username"
    @click="openProfile"
  >
    <img v-if="user.avatarUrl" :src="user.avatarUrl" alt="" />
    <template v-else>{{ Array.from(user.username)[0]?.toUpperCase() }}</template>
  </button>
  <dialog ref="modal" aria-labelledby="profile-title" @close="reset()">
    <div class="inline">
      <h2 id="profile-title">个人资料</h2>
      <button class="push" aria-label="关闭" @click="modal?.close()"><X :size="19" /></button>
    </div>
    <div class="identity">
      <span class="avatar large">
        <img v-if="user.avatarUrl" :src="user.avatarUrl" alt="头像" />
        <template v-else>{{ Array.from(user.username)[0]?.toUpperCase() }}</template>
      </span>
      <div class="who">
        <strong>{{ user.username }}</strong
        ><span class="role">{{ user.role === 'admin' ? '管理员' : '普通用户' }}</span>
        <p>{{ user.email }}</p>
      </div>
    </div>
    <div class="switch">
      <button :class="{ active: !editingPassword }" :disabled="busy" @click="reset()">基本资料</button>
      <button :class="{ active: editingPassword }" :disabled="busy" @click="reset(true)">修改密码</button>
    </div>
    <form @submit.prevent="save">
      <template v-if="editingPassword">
        <input type="text" autocomplete="username" :value="user.email" hidden style="display: none" />
        <label
          >当前密码<input type="password" required v-model="current" autocomplete="current-password"
        /></label>
        <label
          >新密码<input type="password" required v-model="password" minlength="6" autocomplete="new-password"
        /></label>
        <label
          >确认新密码<input type="password" required v-model="confirm" autocomplete="new-password"
        /></label>
      </template>
      <template v-else>
        <label>昵称<input required maxlength="64" v-model.trim="username" /></label>
        <label
          >性别<select v-model="gender">
            <option value="unknown">未知</option>
            <option value="female">女</option>
            <option value="male">男</option>
          </select></label
        >
        <div class="upload">
          <input
            ref="picker"
            type="file"
            accept="image/jpeg,image/png,image/webp"
            style="display: none"
            @change="pick"
          />
          <button type="button" class="link" :disabled="busy" @click="picker?.click()">上传头像</button>
          <button type="button" v-if="user.avatarUrl" :disabled="busy" @click="avatar()">删除头像</button>
          <small>JPEG、PNG 或 WebP，最大 5 MB</small>
        </div>
      </template>
      <p v-if="error" class="failed" role="alert">{{ error }}</p>
      <p v-if="message" role="status">{{ message }}</p>
      <button class="btn primary" :disabled="busy">{{ editingPassword ? '更新密码' : '保存资料' }}</button>
    </form>
    <button class="logout" :disabled="busy" @click="logout"><LogOut :size="15" />退出登录</button>
  </dialog>
</template>

<style scoped>
.avatar {
  width: 33px;
  height: 33px;
  border-radius: 50%;
  margin-left: 15px;
  display: inline-grid;
  place-items: center;
  background: var(--brand-soft);
  color: var(--brand);
  font-weight: 650;
  overflow: hidden;
  flex: none;
}
.avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
dialog {
  width: min(434px, 94%);
  padding: 25px;
}
.identity,
.upload,
.switch {
  display: flex;
  align-items: center;
  gap: 13px;
}
.identity {
  margin: 24px 0;
}
.large {
  width: 56px;
  height: 56px;
  margin: 0;
  font-size: 24px;
}
.who {
  overflow-wrap: anywhere;
}
.role {
  font-size: 11px;
  padding: 3px 7px;
  border-radius: 5px;
  color: var(--brand);
  background: var(--brand-soft);
  margin-left: 7px;
}
.who p,
.upload {
  color: #656b83;
  margin-top: 6px;
  font-size: 13px;
}
.upload {
  margin: 16px 0;
  flex-wrap: wrap;
  gap: 9px;
}
.switch {
  gap: 3px;
  background: #f4f4fa;
  border-radius: 9px;
  padding: 4px;
}
.switch button {
  padding: 8px;
  flex: 1;
  border-radius: 7px;
  font-size: 13px;
}
.switch .active {
  color: var(--brand);
  background: white;
  box-shadow: 0 1px 4px rgb(var(--brand-rgb) / 7%);
}
form p {
  margin-top: 12px;
  color: #187456;
}
form .failed {
  color: #b52a47;
}
.primary {
  margin-top: 16px;
}
.logout {
  width: 100%;
  margin-top: 20px;
  color: #6b7087;
  font-size: 13px;
}
@media (max-width: 760px) {
  .avatar {
    margin-left: 8px;
  }
  .large {
    margin-left: 0;
  }
}
</style>
