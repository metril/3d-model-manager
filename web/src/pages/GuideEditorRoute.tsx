/** The guide editor, a full page outside the app shell, with its own event
 * stream: found holes and converted files arrive while it is open. */
import { EventsProvider } from "@/hooks/useEvents";
import { GuideEditorPage } from "@/pages/GuideEditorPage";

export function GuideEditorRoute() {
  return (
    <EventsProvider>
      <GuideEditorPage />
    </EventsProvider>
  );
}
