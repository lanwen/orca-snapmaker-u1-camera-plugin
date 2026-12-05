<script lang="ts">
  let {
    value,
    disabled,
    onchange,
  }: {
    value: boolean | null;
    disabled: boolean;
    onchange: (enabled: boolean) => void;
  } = $props();

  function toggle() {
    if (!disabled && value !== null) {
      onchange(!value);
    }
  }
</script>

<button
  id="light"
  class="control-pill"
  type="button"
  role="switch"
  aria-label="Chamber light"
  aria-checked={value === true}
  disabled={disabled || value === null}
  onclick={toggle}
>
  <span>Light</span>
  <span class="track" aria-hidden="true"><span class="thumb"></span></span>
</button>

<style>
  button {
    pointer-events: auto;
    display: flex;
    align-items: center;
    gap: var(--pill-gap);
    padding: var(--pill-padding-block) var(--pill-padding-inline);
  }
  .track {
    display: inline-flex;
    align-items: center;
    width: 38px;
    height: var(--pill-content-height);
    padding: 3px;
    background: #ffffff35;
    border-radius: 99px;
    transition: background 0.15s;
  }
  .thumb {
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: white;
    transition: transform 0.15s;
  }
  button[aria-checked='true'] .track {
    background: #249b7c;
  }
  button[aria-checked='true'] .thumb {
    transform: translateX(16px);
  }
</style>
