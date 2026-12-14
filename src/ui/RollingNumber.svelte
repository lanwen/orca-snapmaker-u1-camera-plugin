<script lang="ts">
  let {
    value,
    formatted,
    easing = 'ease-out',
  }: { value: number; formatted?: string; easing?: string } = $props();
  const text = $derived(formatted ?? String(value));
  const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)');
  let last: { value: number; text: string } | undefined;
  let roll = $state.raw<{ from: string; down: boolean }>();
  const digits = $derived(align(roll?.from, text));

  function align(from: string | undefined, to: string) {
    const groups = /(\p{Decimal_Number}+)/u;
    const after = to.split(groups);
    const before = from?.split(groups) ?? after;
    const count = Math.max(before.length, after.length);
    return Array.from({ length: count }, (_, index) => {
      const current = after.at(index - count) ?? '';
      const previous = before.at(index - count) ?? '';
      if (index % 2 === 0) {
        return current || previous
          ? [{ current, previous: current && previous ? undefined : previous, separator: true }]
          : [];
      }
      const width = Math.max(current.length, previous.length);
      return Array.from({ length: width }, (_, position) => {
        const digit = current.at(position - width) ?? '';
        const old = previous.at(position - width) ?? '';
        return { current: digit, previous: old !== digit ? old : undefined, separator: false };
      });
    }).flat();
  }

  $effect.pre(() => {
    if (last?.text === text) {
      return;
    }
    roll =
      last && last.value !== value && motion?.matches
        ? { from: last.text, down: value < last.value }
        : undefined;
    last = { value, text };
  });
</script>

<span class="counter">
  <span class="text">{text}</span><span
    class="reels"
    class:down={roll?.down}
    style:--default-easing={easing}
    aria-hidden="true"
    onanimationend={() => (roll = undefined)}
  >
    {#each digits as digit}
      {#key digit.current}
        <span
          class:separator={digit.separator}
          data-current={digit.current}
          data-previous={digit.previous}
        ></span>
      {/key}
    {/each}
  </span>
</span>

<style>
  .counter {
    position: relative;
    display: inline-grid;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .text {
    position: absolute;
    inset: 0;
    opacity: 0;
  }
  .reels {
    display: flex;
    pointer-events: none;
    --direction: 1;
    --timing: var(--roll-duration, 100ms) var(--roll-easing, var(--default-easing)) both;
  }
  .down {
    --direction: -1;
  }
  [data-current]::before {
    content: attr(data-current);
    display: block;
    white-space: pre;
  }
  [data-current='']::before {
    content: attr(data-previous);
    visibility: hidden;
  }
  [data-previous] {
    position: relative;
    clip-path: inset(calc(50% - 0.5em) -0.05em);
  }
  [data-previous]::after {
    content: attr(data-previous);
    position: absolute;
    inset: 0;
  }
  [data-previous]:not(.separator)::before {
    animation: arrive var(--timing);
  }
  [data-previous]:not(.separator)::after {
    animation: depart var(--timing);
  }
  [data-previous=''],
  [data-current=''] {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    animation: expand var(--timing);
  }
  [data-current=''] {
    animation-name: collapse;
  }
  @keyframes expand {
    from {
      grid-template-columns: minmax(0, 0fr);
    }
  }
  @keyframes collapse {
    to {
      grid-template-columns: minmax(0, 0fr);
    }
  }
  @keyframes arrive {
    from {
      opacity: 0.4;
      transform: translateY(calc(0.78em * var(--direction))) perspective(2em)
        rotateX(calc(-75deg * var(--direction)));
    }
  }
  @keyframes depart {
    to {
      opacity: 0.4;
      transform: translateY(calc(-0.78em * var(--direction))) perspective(2em)
        rotateX(calc(75deg * var(--direction)));
    }
  }
</style>
