import { Component, type ReactNode } from "react";

interface State {
  failed: boolean;
}

/**
 * A page that throws (for example because the API's response no longer matches the generated
 * types) must not blank the whole console. The shell, navigation and link lamp stay usable, and
 * the message is fixed text: no stack trace, no response body, nothing from the failure itself.
 */
export class RouteErrorBoundary extends Component<{ children: ReactNode }, State> {
  override state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  override componentDidCatch(error: Error): void {
    // The type only: the message of a rendering error can quote response data.
    console.error(`page crashed: ${error.name}`);
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return (
      <div role="alert" className="alert">
        <p className="label alert-code mb-1">ERR_RENDER</p>
        <p className="text-lg font-semibold">This page could not be displayed</p>
        <p className="mt-1 text-sm">
          The data did not have the expected shape. This usually means the API and the app are out of step: regenerate
          the contract with <code className="mono">npm run api:generate</code> and reload.
        </p>
        <button
          type="button"
          onClick={() => this.setState({ failed: false })}
          className="label mt-3 border border-fail bg-surface px-3 py-1.5 text-ink transition-colors hover:bg-sunken"
        >
          Try again
        </button>
      </div>
    );
  }
}
