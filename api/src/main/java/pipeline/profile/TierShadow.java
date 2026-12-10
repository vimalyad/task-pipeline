package pipeline.profile;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.event.EventListener;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import pipeline.events.EventApplied;
import pipeline.events.EventBus;
import pipeline.notify.NotificationService;
import pipeline.workflow.TaskFamilyWorkflowImpl;

import java.util.*;
import java.util.function.Function;

/**
 * Shadow tier check. Each time a tier.decided event is recorded, the same ladder is decided again by the tier rules of the
 * profile the family is pinned to (families from before profiles: the default profile as it is now) and the outcome is
 * recorded as tier.shadow {java, profile, match, ...}. A mismatch, or a check that cannot run, raises a notification.
 * It only observes: the workflow's tier is never changed.
 */
@Service
public class TierShadow {
    private static final Logger log = LoggerFactory.getLogger(TierShadow.class);

    public record Pin(String profileId, String sha256) { }

    public interface Publisher {
        void publish(String type, String familyId, Integer version, Map<String, Object> payload);
    }

    public interface Notifier {
        void notify(String level, String kind, String familyId, String text, String dedupe);
    }

    private final Function<String, Pin> pins;
    private final Publisher bus;
    private final Notifier notes;
    private final ProfileService profiles;

    @Autowired
    public TierShadow(JdbcTemplate jdbc, EventBus bus, NotificationService notes, ProfileService profiles) {
        this(fid -> jdbc.queryForList("select profile_id, profile_sha256 from families where id=?", fid).stream().findFirst()
                        .map(r -> new Pin((String) r.get("profile_id"), (String) r.get("profile_sha256"))).orElse(new Pin(null, null)),
                bus::publish, notes::notify, profiles);
    }

    public TierShadow(Function<String, Pin> pins, Publisher bus, Notifier notes, ProfileService profiles) {
        this.pins = pins;
        this.bus = bus;
        this.notes = notes;
        this.profiles = profiles;
    }

    /** java: the tier the workflow recorded; profile: the rules' tier (null = undecided). They match when equal, or when
     *  neither the profile nor computeTier can decide the ladder (a stage they need never ran; the recorded tier stands). */
    public static Map<String, Object> compare(Map<String, Object> ladder, TierRules rules) {
        String java = ladder.get("tier") == null ? null : String.valueOf(ladder.get("tier"));
        TierRules.Decision d = rules.explain(ladder);
        String javaRules = TaskFamilyWorkflowImpl.computeTier(ladder);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("java", java);
        out.put("profile", d.tier());
        out.put("match", (d.tier() == null && javaRules == null)
                || (d.tier() != null && Objects.equals(d.tier(), java) && Objects.equals(d.tier(), javaRules)));
        out.put("java_rules", javaRules);
        out.put("rule", d.rule());
        if (d.missingStage() != null) out.put("missing_stage", d.missingStage());
        return out;
    }

    @EventListener
    public void onEvent(EventApplied e) {
        if (!"tier.decided".equals(e.type())) return;
        Object f = e.event().get("family_id");
        if (f == null) return;
        String fam = String.valueOf(f);
        Integer ver = e.event().get("version") instanceof Number n ? n.intValue() : null;
        String eventId = String.valueOf(e.event().get("id"));
        Map<String, Object> ladder = e.payload();
        Map<String, Object> out;
        try {
            Pin pin = pins.apply(fam);
            boolean pinned = pin.profileId() != null;
            ProfileService.Loaded p = profiles.rules(pinned ? pin.profileId() : profiles.defaultProfile(), pinned ? pin.sha256() : null);
            out = compare(ladder, p.rules());
            out.put("profile_id", p.id());
            out.put("profile_sha256", p.sha256());
            out.put("pinned", pinned);
        } catch (Exception ex) {
            log.warn("tier shadow for {} v{}: {}", fam, ver, ex.toString());
            out = new LinkedHashMap<>();
            out.put("java", ladder.get("tier") == null ? null : String.valueOf(ladder.get("tier")));
            out.put("profile", null);
            out.put("match", false);
            out.put("error", String.valueOf(ex.getMessage()));
        }
        out.put("decided_event", eventId);
        try {
            bus.publish("tier.shadow", fam, ver, out);
        } catch (Exception ex) {
            log.warn("tier.shadow for {} v{} not published: {}", fam, ver, ex.toString());
        }
        if (out.containsKey("error"))
            notes.notify("warn", "tier.shadow_error", fam, fam + " v" + ver + ": the profile tier check could not run: " + out.get("error"),
                    "tier-shadow:" + eventId);
        else if (!Boolean.TRUE.equals(out.get("match")))
            notes.notify("error", "tier.shadow_mismatch", fam, fam + " v" + ver + ": the " + out.get("profile_id") + " profile gives "
                    + out.get("profile") + " but the workflow decided " + out.get("java") + "; the workflow's tier stands",
                    "tier-shadow:" + eventId);
    }
}
