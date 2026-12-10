package pipeline.events;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.io.IOException;
import java.time.OffsetDateTime;
import java.util.*;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

/** Publishes API-side events, consumes the whole log into Postgres, and fans events out to dashboards. */
@Service
public class EventBus {
    public static final String TOPIC = "pipeline.events";
    private static final Logger log = LoggerFactory.getLogger(EventBus.class);
    private final KafkaTemplate<String, String> kafka;
    private final EventStore store;
    private final ObjectMapper om;
    private final ApplicationEventPublisher spring;
    private final List<SseEmitter> emitters = new CopyOnWriteArrayList<>();

    public EventBus(KafkaTemplate<String, String> kafka, EventStore store, ObjectMapper om, ApplicationEventPublisher spring) {
        this.kafka = kafka;
        this.store = store;
        this.om = om;
        this.spring = spring;
    }

    /** Synchronous publish: returns only once Kafka has acknowledged the event. */
    public Map<String, Object> publish(String type, String familyId, Integer version, Map<String, Object> payload) {
        Map<String, Object> ev = new LinkedHashMap<>();
        ev.put("id", UUID.randomUUID().toString());
        ev.put("ts", OffsetDateTime.now().toString());
        ev.put("type", type);
        ev.put("family_id", familyId);
        ev.put("version", version);
        ev.put("payload", payload);
        try {
            kafka.send(TOPIC, familyId == null ? "global" : familyId, om.writeValueAsString(ev)).get(30, TimeUnit.SECONDS);
        } catch (Exception e) {
            // Kafka down: persist directly so the action is not lost, and keep the event for the log.
            log.warn("Kafka publish failed, writing event directly: {}", e.toString());
            if (store.apply(ev)) applied(ev);
            broadcast(ev);
        }
        return ev;
    }

    @KafkaListener(topics = TOPIC)
    public void consume(ConsumerRecord<String, String> rec) throws Exception {
        Map<String, Object> ev = om.readValue(rec.value(), new TypeReference<>() { });
        if (store.apply(ev)) {
            applied(ev);
            broadcast(ev);
        }
    }

    /** Lets in-process listeners (the queue scheduler) react once an event is projected. Never throws. */
    private void applied(Map<String, Object> ev) {
        try { spring.publishEvent(new EventApplied(ev)); }
        catch (Exception e) { log.warn("event listener failed for {}: {}", ev.get("type"), e.toString()); }
    }

    public SseEmitter subscribe() {
        SseEmitter e = new SseEmitter(0L);
        emitters.add(e);
        e.onCompletion(() -> emitters.remove(e));
        e.onTimeout(() -> emitters.remove(e));
        e.onError(x -> emitters.remove(e));
        return e;
    }

    /** Every event goes out as SSE "event"; a notification also goes out as SSE "notification.created" with its feed row. */
    @SuppressWarnings("unchecked")
    private void broadcast(Map<String, Object> ev) {
        Map<String, Object> note = null;
        if ("notification.created".equals(ev.get("type"))) {
            Map<String, Object> p = ev.get("payload") instanceof Map<?, ?> m ? (Map<String, Object>) m : Map.of();
            note = new LinkedHashMap<>();
            note.put("id", ev.get("id")); note.put("ts", ev.get("ts")); note.put("level", p.getOrDefault("level", "info"));
            note.put("kind", p.getOrDefault("kind", "other")); note.put("family_id", ev.get("family_id"));
            note.put("text", p.get("text")); note.put("read", false);
        }
        for (SseEmitter e : emitters) {
            try {
                e.send(SseEmitter.event().name("event").data(ev));
                if (note != null) e.send(SseEmitter.event().name("notification.created").data(note));
            }
            catch (IOException | IllegalStateException x) { emitters.remove(e); }
        }
    }
}
