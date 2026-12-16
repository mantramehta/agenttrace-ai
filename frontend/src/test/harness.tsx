import { render } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { AppRoutes } from "../App";
import { HealthProvider } from "../api/health";

/** Shows the router's location and gives tests browser-style back and forward buttons. */
function Controls() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <div>
      <output data-testid="location">{location.pathname + location.search}</output>
      <button type="button" onClick={() => navigate(-1)}>
        test-back
      </button>
      <button type="button" onClick={() => navigate(1)}>
        test-forward
      </button>
    </div>
  );
}

export function renderApp(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <HealthProvider intervalMs={3_600_000}>
        <AppRoutes />
        <Controls />
      </HealthProvider>
    </MemoryRouter>,
  );
}
