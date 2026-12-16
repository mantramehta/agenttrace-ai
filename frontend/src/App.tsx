import { Navigate, Route, Routes } from "react-router";
import { Layout } from "./components/Layout";
import { ComparisonsPage } from "./pages/ComparisonsPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { RunDetailsPage } from "./pages/RunDetailsPage";
import { RunsPage } from "./pages/RunsPage";
import { TrialDetailsPage } from "./pages/TrialDetailsPage";
import { routes } from "./routes";

/** The route table. The router itself is supplied by main.tsx (or by a test). */
export function AppRoutes() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Navigate to={routes.runs()} replace />} />
        <Route path="runs" element={<RunsPage />} />
        <Route path="runs/:runId" element={<RunDetailsPage />} />
        <Route path="trials/:trialId" element={<TrialDetailsPage />} />
        <Route path="comparisons" element={<ComparisonsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
