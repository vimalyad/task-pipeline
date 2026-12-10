package pipeline.events;

import java.util.Map;

/** Spring application event fired after a new event has been projected into Postgres. */
public record EventApplied(Map<String, Object> event) {
    public String type() {
        return String.valueOf(event.get("type"));
    }

    @SuppressWarnings("unchecked")
    public Map<String, Object> payload() {
        return event.get("payload") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
    }
}
