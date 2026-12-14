import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { defineConfig } from 'vitest/config';
import { svelte } from '@sveltejs/vite-plugin-svelte';

const pageConfig = (counters: boolean) =>
  defineConfig({
    plugins: [
      svelte(),
      {
        name: 'self-contained-page',
        enforce: 'post',
        generateBundle(_options, bundle) {
          const files = Object.values(bundle);
          const script = files.find((file) => file.type === 'chunk');
          const style = files.find(
            (file) => file.type === 'asset' && file.fileName.endsWith('.css'),
          );
          if (
            !script ||
            script.type !== 'chunk' ||
            files.length !== 2 ||
            !style ||
            style.type !== 'asset'
          ) {
            throw new Error('The page must build to one script and one stylesheet.');
          }
          const template = readFileSync('src/camera.html', 'utf8');
          // Hash exactly the escaped bytes placed between the script tags.
          const code = script.code.replaceAll('</script', '<\\/script');
          const hash = createHash('sha256').update(code, 'utf8').digest('base64');
          const page = template
            .replace('__CAMERA_SCRIPT_HASH__', () => hash)
            .replace('<!-- CAMERA_STYLE -->', () => `<style>${style.source}</style>`)
            .replace('<!-- CAMERA_SCRIPT -->', () => `<script>${code}</script>`);
          for (const name of Object.keys(bundle)) {
            delete bundle[name];
          }
          const fileName = counters ? 'counters.html' : 'camera.html';
          this.emitFile({ type: 'asset', fileName, source: page });
        },
      },
    ],
    resolve: process.env.VITEST ? { conditions: ['browser'] } : undefined,
    build: {
      outDir: counters ? 'dist/screenshots' : 'dist/ui',
      emptyOutDir: !counters,
      target: ['chrome80', 'firefox78', 'safari14'],
      lib: {
        entry: counters ? 'src/ui/counters.ts' : 'src/ui/main.ts',
        name: 'U1Camera',
        formats: ['iife'],
      },
    },
    test: { environment: 'jsdom', include: ['tests/**/*.test.ts'] },
  });

export default defineConfig(({ mode }) => pageConfig(mode === 'counters'));
