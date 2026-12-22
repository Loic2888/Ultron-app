import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import { AlertTriangle, RotateCcw, X } from 'lucide-react';

interface Props {
  children: ReactNode;
  /** Shown in the message: which tab failed. */
  title: string;
  /** Closes the tab that failed ("back": the rest of the app stays usable). */
  onClose: () => void;
}

interface State {
  error: Error | null;
}

/**
 * Keeps a crash inside one tab (an editor, a chat, a page…) from taking the whole
 * screen down: the tab strip and the file tree stay usable, and the broken tab
 * can be closed. Put it under a `key` that changes with the tab so that opening
 * another tab shows it again.
 */
export class TabErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Tab crashed:', error, info);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="flex items-center justify-center h-full p-8" role="alert">
        <div className="text-center max-w-sm">
          <div
            className="w-12 h-12 rounded-2xl flex items-center justify-center mx-auto mb-4"
            style={{ background: 'rgba(220,38,38,0.1)', color: 'var(--color-error)' }}
          >
            <AlertTriangle size={24} />
          </div>
          <h2 className="text-lg font-semibold mb-2" style={{ color: 'var(--color-text)' }}>
            This tab could not be shown
          </h2>
          <p className="text-sm mb-1" style={{ color: 'var(--color-text-secondary)' }}>
            {this.props.title}
          </p>
          <p className="text-xs mb-4 break-words" style={{ color: 'var(--color-text-secondary)' }}>
            {error.message || 'An unexpected error occurred.'}
          </p>
          <div className="flex items-center justify-center gap-2">
            <button
              type="button"
              onClick={this.props.onClose}
              className="metal-btn inline-flex items-center gap-2 px-4 py-2 text-sm font-medium cursor-pointer"
            >
              <X size={14} />
              Close this tab
            </button>
            <button
              type="button"
              onClick={() => this.setState({ error: null })}
              className="metal-btn inline-flex items-center gap-2 px-4 py-2 text-sm font-medium cursor-pointer"
            >
              <RotateCcw size={14} />
              Try again
            </button>
          </div>
        </div>
      </div>
    );
  }
}
