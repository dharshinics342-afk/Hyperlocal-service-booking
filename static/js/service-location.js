document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-location-button]").forEach((button) => {
    button.addEventListener("click", () => {
      const status = document.querySelector("[data-location-status]");
      if (!navigator.geolocation) {
        if (status) status.textContent = "Location is not available in this browser.";
        return;
      }

      button.disabled = true;
      if (status) status.textContent = "Finding your location…";
      navigator.geolocation.getCurrentPosition(
        (position) => {
          document.getElementById(button.dataset.latTarget).value = position.coords.latitude.toFixed(6);
          document.getElementById(button.dataset.lonTarget).value = position.coords.longitude.toFixed(6);
          if (status) status.textContent = "Location added for nearby matching.";
          button.disabled = false;
        },
        () => {
          if (status) status.textContent = "Could not get your location. You can continue without it.";
          button.disabled = false;
        },
        { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 },
      );
    });
  });
});
