alpha  <- 0.025  # overall one-sided type I error rate
alpha1 <- 0.001  # nominal one-sided level at the interim analysis
t1     <- 0.75   # information fraction at the interim analysis
cat("Inputs: alpha =", alpha, "; alpha1 =", alpha1, "; information fraction =", t1, "\n")

# Z2 = sqrt(t1) * Z1 + sqrt(1 - t1) * W, with W independent of Z1.
c1 <- qnorm(1 - alpha1)
no_rejection <- function(c2) {
  integrate(
    function(z1) dnorm(z1) * pnorm((c2 - sqrt(t1) * z1) / sqrt(1 - t1)),
    lower = -Inf, upper = c1, rel.tol = 1e-12
  )$value
}
c2 <- uniroot(function(c2) no_rejection(c2) - (1 - alpha), c(1, 3), tol = 1e-10)$root
cat("Method: integration of the conditional normal probability over the interim statistic\n")
cat(sprintf("Final boundary z = %.4f; final nominal one-sided level = %.5f\n", c2, 1 - pnorm(c2)))
