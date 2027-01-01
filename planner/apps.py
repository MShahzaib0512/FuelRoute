from django.apps import AppConfig


class PlannerConfig(AppConfig):
    name = "planner"

    def ready(self):
        """
        Load the station cache when Django starts.

        Parameters
        ----------
        None

        Returns
        -------
        None

        Examples
        --------
        Django calls this method automatically before the first trip.
        """
        from .locations import load_stations

        load_stations()
