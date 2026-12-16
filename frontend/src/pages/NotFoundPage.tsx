import { Link } from "react-router";
import { PageHeader } from "../components/PageHeader";
import { routes } from "../routes";

export function NotFoundPage() {
  return (
    <PageHeader
      eyebrow="404"
      title="Page not found"
      description={
        <>
          There is nothing at this address.{" "}
          <Link to={routes.runs()} className="font-medium text-accent underline underline-offset-4">
            Back to runs
          </Link>
        </>
      }
    />
  );
}
