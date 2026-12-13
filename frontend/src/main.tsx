import '@fontsource/playfair-display/500.css';
import '@fontsource/playfair-display/700.css';
import '@fontsource/source-sans-3/400.css';
import '@fontsource/source-sans-3/600.css';
import '@fontsource/source-sans-3/700.css';
import './styles/index.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { env } from './lib/env';

async function enableMocking() {
  // Inline env check (not `env.useMocks`, which the bundler cannot fold) so production builds drop
  // the mock code entirely. Dev only; VITE_MOCK_AREAS may still turn it off (empty list).
  if (!import.meta.env.DEV || import.meta.env.VITE_USE_MOCKS !== 'true') return;
  if (!env.useMocks) return;
  const { startMockWorker } = await import('./mocks/browser');
  await startMockWorker();
}

void enableMocking()
  .catch((error: unknown) => console.error('[mocks] Could not start the mock backend.', error))
  .then(() => {
    createRoot(document.getElementById('root')!).render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
  });
