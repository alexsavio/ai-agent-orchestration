<script setup lang="ts">
import { useEventListener } from "@vueuse/core";
import Menu from "primevue/menu";
import { computed, nextTick, ref } from "vue";
import { useActionMenu } from "#/composables/useActionMenu";
import { getMessage } from "#/i18n";
import type { ActionMenuItem } from "#/types";

const props = defineProps<{ actions: ActionMenuItem[]; label: string }>();
const button = ref<HTMLButtonElement>();
const menu = ref<InstanceType<typeof Menu>>();
const { open, toggle, close } = useActionMenu();
const buttonClass = computed(() => ({ "menu-button-open": open.value }));
const shortcutMessage = navigator.platform.startsWith("Mac") ? "optionShortcut" : "altShortcut";

interface MenuEntry {
  label?: string;
  icon?: string;
  disabled?: boolean;
  separator?: boolean;
  command?: () => void;
  shortcutHint?: string;
  ariaShortcut?: string;
}

function menuItem(action: ActionMenuItem): MenuEntry {
  const key = action.shortcut?.slice(-1);

  return {
    label: action.label,
    icon: action.icon,
    disabled: action.busy,
    command: action.run,
    shortcutHint: key ? getMessage(shortcutMessage, { key }) : undefined,
    ariaShortcut: key ? `Alt+${key}` : undefined,
  };
}

const model = computed<MenuEntry[]>(() =>
  props.actions.flatMap((action, index) =>
    action.separated && index > 0 ? [{ separator: true }, menuItem(action)] : [menuItem(action)],
  ),
);

function handleToggle(event: Event): void {
  toggle();
  menu.value?.toggle(event);
}

function handleHide(): void {
  close();
}

function handleEscape(event: KeyboardEvent): void {
  event.preventDefault();
  event.stopPropagation();
  menu.value?.hide();
  close();
  void nextTick(() => button.value?.focus());
}

function isAltShortcut(event: KeyboardEvent): boolean {
  return event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.isComposing;
}

function runActionShortcut(action: ActionMenuItem | undefined): void {
  if (action && !action.busy) {
    menu.value?.hide();
    action.run();
  }
}

function handleShortcut(event: KeyboardEvent): void {
  if (!isAltShortcut(event)) {
    return;
  }

  const isMenu = event.code === "KeyA";
  const action = props.actions.find(({ shortcut }) => shortcut === event.code);

  if (!isMenu && !action) {
    return;
  }

  event.preventDefault();

  if (event.repeat) {
    return;
  }

  if (isMenu) {
    button.value?.click();
  } else {
    runActionShortcut(action);
  }
}

useEventListener(document, "keydown", handleShortcut, { capture: true });
</script>

<template>
  <button
    id="actions-menu"
    ref="button"
    type="button"
    class="menu-button"
    :class="buttonClass"
    :aria-label="label"
    aria-haspopup="menu"
    aria-controls="actions-menu-popup"
    :aria-expanded="open"
    aria-keyshortcuts="Alt+A"
    @click="handleToggle"
  >
    <i class="pi pi-bars" aria-hidden="true" />
  </button>
  <Menu
    id="actions-menu-popup"
    ref="menu"
    popup
    append-to="self"
    :model="model"
    class="action-menu-overlay"
    @hide="handleHide"
    @keydown.esc="handleEscape"
  >
    <template #item="{ item, props: itemProps }">
      <a
        v-bind="itemProps.action"
        :aria-disabled="Boolean(item.disabled)"
        :aria-keyshortcuts="item.ariaShortcut"
      >
        <span class="menu-item-icon">
          <i class="pi" :class="item.icon" aria-hidden="true" />
        </span>
        <span class="menu-item-label">{{ item.label }}</span>
        <kbd v-if="item.shortcutHint" class="menu-item-shortcut" aria-hidden="true">
          {{ item.shortcutHint }}
        </kbd>
      </a>
    </template>
  </Menu>
</template>
