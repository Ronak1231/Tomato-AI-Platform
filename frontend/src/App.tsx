import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { Layout } from "./components/Layout";
import { GatewayWarmup } from "./components/GatewayWarmup";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { TeamsPage } from "./pages/TeamsPage";
import { ProvidersPage } from "./pages/ProvidersPage";
import { UsagePage } from "./pages/UsagePage";
import { BudgetsPage } from "./pages/BudgetsPage";
import { CachePage } from "./pages/CachePage";
import { GuardrailsPage } from "./pages/GuardrailsPage";
import { PromptsPage } from "./pages/PromptsPage";
import { EvaluationsPage } from "./pages/EvaluationsPage";
import { TracingPage } from "./pages/TracingPage";
import { RefundAgentPage } from "./pages/RefundAgentPage";
import { SettingsPage } from "./pages/SettingsPage";
import { AboutPage } from "./pages/AboutPage";
import { SampleSitePage } from "./pages/SampleSitePage";
import { ExperimentsPage } from "./pages/ExperimentsPage";

function ProtectedRoutes() {
  const { user, loading, warmingUp, refresh } = useAuth();
  if (warmingUp) {
    return <GatewayWarmup progress={warmingUp} onRetry={() => void refresh()} />;
  }
  if (loading) {
    return (
      <div className="auth-wrap">
        <div style={{ color: "#cbd5e1", fontSize: 14 }}>Loading Tomato Control Plane...</div>
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/teams" element={<TeamsPage />} />
        <Route path="/providers" element={<ProvidersPage />} />
        <Route path="/usage" element={<UsagePage />} />
        <Route path="/budgets" element={<BudgetsPage />} />
        <Route path="/cache" element={<CachePage />} />
        <Route path="/guardrails" element={<GuardrailsPage />} />
        <Route path="/prompts" element={<PromptsPage />} />
        <Route path="/evaluations" element={<EvaluationsPage />} />
        <Route path="/experiments" element={<ExperimentsPage />} />
        <Route path="/tracing" element={<TracingPage />} />
        <Route path="/refund-agent" element={<RefundAgentPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/about" element={<AboutPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Layout>
  );
}

export function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/sample-app" element={<SampleSitePage />} />
          <Route path="/*" element={<ProtectedRoutes />} />
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  );
}
export default App;
