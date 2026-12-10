package pipeline.api;

import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;

/** Serves the React app for client-side routes. */
@Controller
public class SpaController {
    @GetMapping({"/", "/families/**", "/findings", "/costs", "/research", "/research/**", "/queue", "/login", "/files"})
    public String index() {
        return "forward:/index.html";
    }
}
