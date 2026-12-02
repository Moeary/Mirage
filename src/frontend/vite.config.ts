import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: { rollupOptions: { output: { manualChunks: {
    react: ['react', 'react-dom'], map: ['leaflet', './src/data/land.geojson?raw'],
  } } } },
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
});

