import { useEffect, useMemo, useRef } from 'react';
import { DiffEditor, type DiffOnMount } from '@monaco-editor/react';

import './monacoSetup';
import { languageFor } from './diffModel';

const LINE = 19;

/**
 * One before/after, read-only, with Monaco's own diff editor (loaded on demand: this
 * file is only imported lazily, together with the editor's workers).
 */
export default function DiffView({ path, before, after }: { path: string; before: string; after: string }) {
  const editorRef = useRef<Parameters<DiffOnMount>[0] | null>(null);
  // Monaco throws when the models go before the widget lets them go: detach them first.
  useEffect(
    () => () => {
      try {
        editorRef.current?.setModel(null);
      } catch {
        // already disposed
      }
    },
    [],
  );
  const rows = useMemo(() => Math.max(lineCount(before), lineCount(after)), [before, after]);
  const height = Math.min(320, Math.max(60, rows * LINE + 24));
  return (
    <div className="overflow-hidden rounded" style={{ height, border: '1px solid #000' }} data-testid="diff-view">
      <DiffEditor
        original={before}
        modified={after}
        language={languageFor(path)}
        theme="jarvis"
        onMount={(editor) => {
          editorRef.current = editor;
        }}
        options={{
          readOnly: true,
          renderSideBySide: false,
          automaticLayout: true,
          minimap: { enabled: false },
          scrollBeyondLastLine: false,
          fontSize: 12,
          lineNumbers: 'off',
          folding: false,
          renderOverviewRuler: false,
          scrollbar: { alwaysConsumeMouseWheel: false },
          originalEditable: false,
        }}
      />
    </div>
  );
}

function lineCount(s: string): number {
  let n = 1;
  for (let i = s.indexOf('\n'); i !== -1; i = s.indexOf('\n', i + 1)) n += 1;
  return n;
}
